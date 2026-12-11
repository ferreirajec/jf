import { describe, expect, it } from "vitest";
import { formatReading, formatThresholds } from "./HealthSection";

describe("health formatting", () => {
  it("formats readings with units", () => {
    expect(formatReading({ value: 51.2, unit: "°C" })).toBe("51.2 °C");
    expect(formatReading({ value: 7800, unit: "RPM" })).toBe("7800 RPM");
    expect(formatReading({ value: null, unit: null })).toBe("—");
  });
  it("lists the thresholds that exist", () => {
    expect(formatThresholds({ threshold_warning: 85, threshold_critical: 95, unit: "°C" })).toBe("warn 85 · crit 95");
    expect(formatThresholds({ threshold_warning: null, threshold_critical: 60, unit: "°C" })).toBe("crit 60");
    expect(formatThresholds({ threshold_warning: null, threshold_critical: null, unit: null })).toBe("");
  });
});
