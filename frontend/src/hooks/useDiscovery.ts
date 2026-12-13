import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { api } from "../services/api";

/** Discovery runs of one device, polled while a run is pending or running. */
export function useDiscovery(deviceId: number) {
  const qc = useQueryClient();
  const runs = useQuery({
    queryKey: ["runs", deviceId],
    queryFn: () => api.discoveryRuns(deviceId),
    refetchInterval: (q) =>
      q.state.data?.some((r) => r.status === "pending" || r.status === "running") ? 1500 : false,
  });

  // When the latest run finishes, refresh the device, its neighbours and its storage.
  const latest = runs.data?.[0];
  const previous = useRef(latest?.status);
  useEffect(() => {
    const was = previous.current;
    previous.current = latest?.status;
    if ((was === "pending" || was === "running") && (latest?.status === "success" || latest?.status === "failed")) {
      qc.invalidateQueries({ queryKey: ["device", deviceId] });
      qc.invalidateQueries({ queryKey: ["neighbors", deviceId] });
      qc.invalidateQueries({ queryKey: ["inventory", deviceId] });
      qc.invalidateQueries({ queryKey: ["health", deviceId] });
      qc.invalidateQueries({ queryKey: ["health-summary"] });
      qc.invalidateQueries({ queryKey: ["firmware"] });
      qc.invalidateQueries({ queryKey: ["devices"] });
      qc.invalidateQueries({ queryKey: ["storage"] });
      qc.invalidateQueries({ queryKey: ["compute"] });
    }
  }, [latest?.status, deviceId, qc]);

  const discover = useMutation({
    mutationFn: () => api.discoverDevice(deviceId),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["runs", deviceId] }),
  });

  const busy = latest?.status === "pending" || latest?.status === "running" || discover.isPending;
  return { runs, latest, discover, busy };
}
