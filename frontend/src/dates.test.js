import { describe, expect, it } from "vitest";
import { formatDay } from "./dates.js";

describe("formatDay", () => {
  it("shows the printed day to a reader west of Greenwich", () => {
    process.env.TZ = "America/Los_Angeles";
    const drawn = "2026-03-14T00:00:00Z";
    // The bug, reproduced: local formatting puts it on the 13th here.
    expect(new Date(drawn).toLocaleDateString("en-US", { day: "numeric" })).toBe("13");
    expect(formatDay(drawn, { day: "numeric" })).toBe("14");
    expect(formatDay("2026-01-01T00:00:00Z", { month: "short", year: "numeric" })).toMatch(/Jan.*2026/);
  });
});
