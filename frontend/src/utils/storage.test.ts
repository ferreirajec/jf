import { describe, expect, it } from "vitest";
import type { ReadinessReport, StorageParams } from "../types/api";
import {
  canProvision,
  formatCapacity,
  readinessBadge,
  readinessHistory,
  splitList,
  storageJobSummary,
  storageRules,
  storageTerms,
  usageColor,
  usagePercent,
  volumeNameError,
} from "./storage";

const GIB = 1024 ** 3;

describe("storage helpers", () => {
  it("formats capacity in binary units", () => {
    expect(formatCapacity(500 * GIB)).toBe("500 GiB");
    expect(formatCapacity(12 * 1024 * GIB)).toBe("12.0 TiB");
    expect(formatCapacity(1.5 * GIB)).toBe("1.5 GiB");
    expect(formatCapacity(10 * 1024 ** 2)).toBe("10 MiB");
    expect(formatCapacity(null)).toBe("—");
  });

  it("computes usage and its colour against the limit", () => {
    expect(usagePercent(82, 100)).toBe(82);
    expect(usagePercent(1, 3)).toBe(33.3);
    expect(usagePercent(5, 0)).toBeNull();
    expect(usageColor(91, 90)).toBe("bg-red-500");
    expect(usageColor(82.5, 90)).toBe("bg-amber-500");
    expect(usageColor(40, 90)).toBe("bg-emerald-500");
    expect(usageColor(null, 90)).toBe("bg-slate-300");
  });

  it("validates volume names like the backend", () => {
    expect(volumeNameError("app_01")).toBeNull();
    expect(volumeNameError("_tmp")).toBeNull();
    expect(volumeNameError("9vol")).not.toBeNull();
    expect(volumeNameError("app-01")).not.toBeNull();
    expect(volumeNameError("")).toBe("required");
  });

  it("splits lists of clients and initiators", () => {
    expect(splitList(" 10.0.0.0/24, 10.0.1.5\n10.0.2.0/24 ;")).toEqual(["10.0.0.0/24", "10.0.1.5", "10.0.2.0/24"]);
    expect(splitList("")).toEqual([]);
  });

  it("summarises a storage job", () => {
    const base: StorageParams = {
      operation: "create-volume",
      platform: "netapp_ontap",
      svm: "svm_san",
      name: "db01",
      pool: "aggr1_n1",
      size_bytes: 200 * GIB,
      protocol: "iscsi",
      nfs_clients: [],
      initiators: ["iqn.1994-05.com.redhat:db01"],
      os_type: "linux",
      lun_size_bytes: 150 * GIB,
    };
    expect(storageJobSummary(base)).toBe(
      "Create volume svm_san/db01 · 200 GiB · aggr1_n1 · iSCSI LUN 150 GiB for iqn.1994-05.com.redhat:db01",
    );
    expect(storageJobSummary({ ...base, operation: "delete-volume" })).toBe("Delete volume svm_san/db01");
    expect(storageJobSummary({ ...base, operation: "resize-volume", size_bytes: 400 * GIB })).toBe(
      "Resize volume svm_san/db01 · 400 GiB",
    );
  });
});

describe("storage platforms", () => {
  it("names the objects as each array does", () => {
    expect(storageTerms(null).pools).toBe("Aggregates");
    expect(storageTerms("netapp_ontap").svm).toBe("SVM");
    expect(storageTerms("hpe_nimble").pools).toBe("Pools");
    expect(storageTerms("hpe_alletra").pool).toBe("CPG");
    expect(storageTerms("something_else").pools).toBe("Aggregates");
  });

  it("provisions on ONTAP and the HPE arrays", () => {
    expect(canProvision(null)).toBe(true);
    expect(canProvision("netapp_ontap")).toBe(true);
    expect(canProvision("hpe_nimble")).toBe(true);
    expect(canProvision("hpe_alletra")).toBe(true);
    expect(canProvision("vmware_vcenter")).toBe(false);
  });

  it("checks volume names as each array does", () => {
    expect(volumeNameError("app-db01", "hpe_nimble")).toBeNull();
    expect(volumeNameError("app_db01", "hpe_nimble")).not.toBeNull();
    expect(volumeNameError("-x", "hpe_nimble")).not.toBeNull();
    expect(volumeNameError("vv_app.01-a", "hpe_alletra")).toBeNull();
    expect(volumeNameError("v".repeat(32), "hpe_alletra")).toBe("at most 31 characters");
    expect(volumeNameError("app-01", "netapp_ontap")).not.toBeNull();
  });

  it("offers block protocols on the HPE arrays", () => {
    expect(storageRules("hpe_alletra").protocols).toEqual(["iscsi", "fc", "none"]);
    expect(storageRules(null).protocols).toEqual(["nfs", "iscsi", "none"]);
    expect(storageRules("hpe_nimble").canShrink).toBe(false);
    expect(storageRules("netapp_ontap").separateLun).toBe(true);
  });

  it("summarises HPE jobs", () => {
    const p: StorageParams = {
      operation: "create-volume",
      platform: "hpe_alletra",
      svm: "alletra-mp01",
      name: "vv-app01",
      pool: "SSD_r6",
      size_bytes: 100 * GIB,
      protocol: "fc",
      nfs_clients: [],
      initiators: ["21:00:f4:e9:d4:a1:b2:c3"],
      os_type: null,
      lun_size_bytes: null,
    };
    expect(storageJobSummary(p)).toBe(
      "Create volume alletra-mp01/vv-app01 · 100 GiB · SSD_r6 · FC for 21:00:f4:e9:d4:a1:b2:c3",
    );
  });
});

describe("readiness badge", () => {
  const base = {
    checked_at: "2026-12-14T08:00:00Z",
    trigger: "scheduled" as const,
    ready: true,
    errors: 0,
    warnings: 0,
    summary: "12 checks: 12 ok",
    failure: null,
  };
  it("covers never checked, failed, not ready, warnings and ready", () => {
    expect(readinessBadge(null).label).toBe("Not checked");
    const failed = readinessBadge({ ...base, ready: false, summary: "could not be checked", failure: "timed out" });
    expect(failed.label).toBe("Check failed");
    expect(failed.title).toContain("Scheduled check");
    expect(failed.title).toContain("timed out");
    expect(readinessBadge({ ...base, ready: false, errors: 1 }).label).toBe("Not ready · 1 error");
    expect(readinessBadge({ ...base, ready: false, errors: 3 }).style).toContain("red");
    expect(readinessBadge({ ...base, warnings: 2 }).label).toBe("Ready · 2 warnings");
    const ok = readinessBadge({ ...base, trigger: "manual" });
    expect(ok.label).toBe("Ready");
    expect(ok.title).toContain("Manual check");
  });
});

describe("readinessHistory", () => {
  const report = (over: Partial<ReadinessReport>): ReadinessReport => ({
    device_id: 1,
    hostname: "nimble-grp01",
    checked_at: "2026-12-14T10:00:00Z",
    trigger: "scheduled",
    ready: true,
    errors: 0,
    warnings: 0,
    summary: "no errors",
    failure: null,
    checks: [],
    ...over,
  });

  it("marks where the outcome changed, newest first", () => {
    const rows = readinessHistory([
      report({ ready: false, errors: 2, summary: "2 error(s)" }),
      report({ trigger: "manual" }),
      report({}),
      report({ ready: false, summary: "could not be checked", failure: "timed out" }),
    ]);
    expect(rows.map((r) => r.badge.label)).toEqual(["Not ready · 2 errors", "Ready", "Ready", "Check failed"]);
    expect(rows.map((r) => r.changed)).toEqual([true, false, true, false]);
    expect(rows[1].trigger).toBe("manual");
    expect(rows[3].detail).toBe("timed out");
  });

  it("is empty without results", () => {
    expect(readinessHistory([])).toEqual([]);
  });
});
