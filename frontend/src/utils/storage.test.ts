import { describe, expect, it } from "vitest";
import type { StorageParams } from "../types/api";
import {
  canProvision,
  formatCapacity,
  splitList,
  storageJobSummary,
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

  it("provisions on ONTAP only", () => {
    expect(canProvision(null)).toBe(true);
    expect(canProvision("netapp_ontap")).toBe(true);
    expect(canProvision("hpe_nimble")).toBe(false);
    expect(canProvision("hpe_alletra")).toBe(false);
  });
});
