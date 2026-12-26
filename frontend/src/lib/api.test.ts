import { describe, expect, it } from "vitest";
import {
  formatDuration,
  formatISODateShort,
  formatLanguageLabel,
  formatReason,
  humanizeTimelineEvent,
  parseApiErrorMessage,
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
});
