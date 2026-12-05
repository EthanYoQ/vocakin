import { describe, expect, it } from "vitest";
import type { LevelView } from "./api";
import { filledSegments, nextStoryText, segments } from "./friendship";

const lv = (level: number, points: number, floor: number, next_at: number | null): LevelView => ({
  level,
  points,
  floor,
  next_at,
});

describe("好友进度条", () => {
  it("按本级跨度折成 10 格，有点数至少 1 格，没升级前不满格", () => {
    expect(filledSegments(lv(1, 0, 0, 3))).toBe(0);
    expect(filledSegments(lv(1, 2, 0, 3))).toBe(6);
    expect(filledSegments(lv(5, 26, 25, 40))).toBe(1);
    expect(filledSegments(lv(5, 39, 25, 40))).toBe(9);
    expect(filledSegments(lv(6, 41, 40, null))).toBe(10);
  });

  it("这次新增的格子标成 new", () => {
    expect(segments(lv(3, 9, 8, 15), lv(3, 11, 8, 15))).toEqual([
      "on", "new", "new", "new", "off", "off", "off", "off", "off", "off",
    ]);
  });

  it("升级时把上一级的条补满，补上的格子是这次新增的", () => {
    expect(segments(lv(1, 1, 0, 3), lv(2, 4, 3, 8))).toEqual([
      "on", "on", "on", "new", "new", "new", "new", "new", "new", "new",
    ]);
  });

  it("没拿到星星时没有新格子", () => {
    const same = lv(2, 5, 3, 8);
    expect(segments(same, same).filter((s) => s === "new")).toEqual([]);
  });
});

describe("下一个小故事", () => {
  it("Lv K 时等的是第 K 个，满级换成都讲完了", () => {
    expect(nextStoryText(lv(1, 1, 0, 3), "BengBeng")).toBe("再 2 颗星，听它讲第 1 个小故事");
    expect(nextStoryText(lv(3, 12, 8, 15), "BengBeng", "BengBeng 会讲")).toBe("再 3 颗星，BengBeng 会讲第 3 个小故事");
    expect(nextStoryText(lv(6, 40, 40, null), "BengBeng")).toBe("BengBeng 的 5 个小故事都讲给你听啦");
  });
});
