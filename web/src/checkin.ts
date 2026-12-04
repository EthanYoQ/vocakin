// 打卡视图的纯函数：日历格子、离点亮今天还差多少。规则在服务端算好，这里只负责摆放。
import type { CalendarKind, CheckinView } from "./api";

export type CellKind = CalendarKind | "today" | "none";
export interface Cell {
  day: string;
  kind: CellKind;
}

export const CHECKIN_TURNS = 5;
export const CHECKIN_SECONDS = 180;

function addDays(iso: string, n: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

/** 以今天结尾的连续 count 天。今天还没达标显示为 today，服务端没给的日子显示为 none。 */
export function calendarCells(view: CheckinView, count: number): Cell[] {
  const kinds = new Map(view.days.map((d) => [d.day, d.kind]));
  return Array.from({ length: count }, (_, i) => {
    const day = addDays(view.today, i - count + 1);
    const kind = kinds.get(day) ?? (day === view.today ? "today" : "none");
    return { day, kind };
  });
}

/** 今天还没点亮时，还差几轮（按轮数算，比 3 分钟更好懂）。 */
export function turnsToGo(view: CheckinView): number {
  if (view.today_done) return 0;
  return Math.max(1, CHECKIN_TURNS - view.today_turns);
}

/** 昨天是不是刚被补签卡补上。 */
export function madeUpYesterday(view: CheckinView): boolean {
  return view.days.some((d) => d.day === addDays(view.today, -1) && d.kind === "made_up");
}
