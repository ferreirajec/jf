import { describe, expect, it } from "vitest";
import { summarize } from "../components/HardwareSection";
import type { InventoryItem } from "../types/api";
import { parseVersions } from "./FirmwarePage";

describe("parseVersions", () => {
  it("splits lines and commas, trims and drops duplicates", () => {
    expect(parseVersions(" 15.2(4)E10\n15.2(4)E9, 15.2(4)E10 ,\n\n")).toEqual(["15.2(4)E10", "15.2(4)E9"]);
  });
});

describe("summarize", () => {
  it("counts components with singular and plural labels", () => {
    const item = (category: string) => ({ category }) as InventoryItem;
    expect(summarize(["chassis", "power-supply", "power-supply", "transceiver"].map(item))).toBe(
      "1 chassis · 2 power supplies · 1 transceiver",
    );
  });
});
