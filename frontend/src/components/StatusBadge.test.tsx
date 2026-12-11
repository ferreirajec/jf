import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { StatusBadge } from "./StatusBadge";

describe("StatusBadge", () => {
  it("renders the status with its colour", () => {
    render(<StatusBadge status="unreachable" />);
    const badge = screen.getByText("unreachable");
    expect(badge.className).toContain("bg-red-100");
  });
});
