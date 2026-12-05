import { describe, expect, it } from "vitest";
import type { WeekView } from "./api";
import { badgeHint, turnsToGo, weekCells } from "./week";

const week = (over: Partial<WeekView> = {}): WeekView => ({
  week_start: "2026-11-30",
  today: "2026-12-03",
  came: [true, true, false, false, false, false, false],
  days: 2,
  today_done: false,
  today_speaking_seconds: 0,
  today_turns: 2,
  badges: [],
  next_badge: 3,
  ...over,
});

describe("weekCells", () => {
  it("周一到周日，今天单独标出来，没来和还没到的日子一个样", () => {
    expect(weekCells(week()).map((c) => c.mark)).toEqual(["came", "came", "open", "today", "open", "open", "open"]);
    expect(weekCells(week()).map((c) => c.label).join("")).toBe("一二三四五六日");
  });

  it("今天算来过了就是 today-came", () => {
    const w = week({ came: [true, true, false, true, false, false, false], days: 3, today_done: true });
    expect(weekCells(w)[3].mark).toBe("today-came");
  });

  it("家长看过去的周时没有今天", () => {
    expect(weekCells(week({ today: "2026-12-09" })).map((c) => c.mark)).not.toContain("today");
  });

  it("周日也能对上", () => {
    expect(weekCells(week({ today: "2026-12-06" }))[6].mark).toBe("today");
  });
});

describe("badgeHint", () => {
  it("只说再来几天拿下一枚，5 天封顶", () => {
    expect(badgeHint(week())).toBe("再来 1 天拿周徽章");
    expect(badgeHint(week({ days: 3, badges: [3], next_badge: 5 }))).toBe("再来 2 天拿周徽章");
    expect(badgeHint(week({ days: 6, badges: [3, 5], next_badge: null }))).toBe("这周的徽章都拿到啦");
  });
});

describe("turnsToGo", () => {
  it("没算来过至少还差 1 轮，算来过了就是 0", () => {
    expect(turnsToGo(week())).toBe(3);
    expect(turnsToGo(week({ today_turns: 9 }))).toBe(1);
    expect(turnsToGo(week({ today_done: true }))).toBe(0);
  });
});
