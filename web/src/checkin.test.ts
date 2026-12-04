import { describe, expect, it } from "vitest";
import type { CheckinView } from "./api";
import { calendarCells, madeUpYesterday, turnsToGo } from "./checkin";

const view = (over: Partial<CheckinView> = {}): CheckinView => ({
  today: "2026-12-05",
  today_done: false,
  today_speaking_seconds: 0,
  today_turns: 2,
  streak: 2,
  streak_at_risk: false,
  total_days: 2,
  makeup_left_this_month: 0,
  days: [
    { day: "2026-12-03", kind: "practiced" },
    { day: "2026-12-04", kind: "made_up" },
  ],
  ...over,
});

describe("calendarCells", () => {
  it("以今天结尾，补签日和没数据的日子分开显示", () => {
    expect(calendarCells(view(), 4)).toEqual([
      { day: "2026-12-02", kind: "none" },
      { day: "2026-12-03", kind: "practiced" },
      { day: "2026-12-04", kind: "made_up" },
      { day: "2026-12-05", kind: "today" },
    ]);
  });

  it("跨月也连续", () => {
    const cells = calendarCells(view({ today: "2026-12-01", days: [] }), 3);
    expect(cells.map((c) => c.day)).toEqual(["2026-11-29", "2026-11-30", "2026-12-01"]);
  });
});

describe("turnsToGo", () => {
  it("没点亮至少还差 1 轮，点亮了就是 0", () => {
    expect(turnsToGo(view())).toBe(3);
    expect(turnsToGo(view({ today_turns: 9 }))).toBe(1);
    expect(turnsToGo(view({ today_done: true }))).toBe(0);
  });
});

it("madeUpYesterday", () => {
  expect(madeUpYesterday(view())).toBe(true);
  expect(madeUpYesterday(view({ days: [] }))).toBe(false);
});
