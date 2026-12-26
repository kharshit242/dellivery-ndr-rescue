import { describe, expect, it } from "vitest";
import {
  formatDuration,
  formatISODateShort,
  formatLanguageLabel,
  formatReason,
  getAvailableIstSlotsForDate,
  getDefaultIstReattemptDate,
  humanizeTimelineEvent,
  parseApiErrorMessage,
  validateIstReattemptInput,
} from "./api";

describe("api formatting and error parsing helpers", () => {
  it("parses FastAPI string and validation-array error payloads cleanly", () => {
    expect(parseApiErrorMessage(422, JSON.stringify({ detail: "line1, landmark, and pincode are required" }))).toBe(
      "line1, landmark, and pincode are required"
    );
    expect(
      parseApiErrorMessage(
        422,
        JSON.stringify({ detail: [{ loc: ["body", "pincode"], msg: "Invalid 6-digit pincode" }] })
      )
    ).toBe("pincode: Invalid 6-digit pincode");
    expect(parseApiErrorMessage(401, "")).toContain("sign in");
    expect(parseApiErrorMessage(502, "<html>Bad Gateway</html>")).toContain("temporarily unavailable");
  });

  it("formats durations, dates, reasons, and language labels", () => {
    expect(formatDuration(0, 0)).toBe("—");
    expect(formatDuration(0, 42)).toBe("42s");
    expect(formatDuration(2, 125)).toBe("2m 5s");
    expect(formatISODateShort("2026-12-26")).toContain("26");
    expect(formatReason("COD_NOT_READY")).toBe("COD Not Ready");
    expect(formatLanguageLabel("hinglish")).toBe("Hinglish");
  });

  it("labels simulated voice events honestly in timeline humanizer", () => {
    const ev = humanizeTimelineEvent({
      id: "1",
      event_type: "voice_call_simulated",
      actor: "ops_human",
      summary: "Previewed simulated voice script in hi",
      details: {},
      created_at: "2026-12-25T10:00:00Z",
    });
    expect(ev.title).toContain("Simulated Voice");
    expect(ev.summary).toContain("Hindi");
  });

  it("computes IST-safe default re-attempt date at 02:00 IST skipping Sunday (AUD-32)", () => {
    // 2026-12-26 02:00 IST == 2026-12-25T20:30:00Z (Saturday in IST, Friday in UTC)
    const satEarlyIst = new Date("2026-12-25T20:30:00Z");
    // Next day is Sunday 2026-12-27 -> must skip to Monday 2026-12-28
    expect(getDefaultIstReattemptDate(satEarlyIst)).toBe("2026-12-28");

    // 2026-12-23 02:00 IST == 2026-12-22T20:30:00Z (Wednesday in IST) -> Thursday 2026-12-24
    const wedEarlyIst = new Date("2026-12-22T20:30:00Z");
    expect(getDefaultIstReattemptDate(wedEarlyIst)).toBe("2026-12-24");
  });

  it("enforces same-day IST slot cutoffs and Sunday blocking client-side (AUD-14, AUD-33)", () => {
    // 2026-12-26 17:48 IST == 2026-12-26T12:18:00Z
    const satEveningIst = new Date("2026-12-26T12:18:00Z");
    expect(getAvailableIstSlotsForDate("2026-12-26", satEveningIst)).toEqual(["evening"]);
    expect(validateIstReattemptInput("2026-12-26", "morning", satEveningIst)).toContain("already passed");
    expect(validateIstReattemptInput("2026-12-26", "evening", satEveningIst)).toBeNull();
    expect(validateIstReattemptInput("2026-12-27", "morning", satEveningIst)).toContain("Sundays");
  });
});
