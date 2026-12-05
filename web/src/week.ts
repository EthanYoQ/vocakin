// 本周来了几天的纯函数：七个格子怎么标、徽章提示、今天还差几轮。规则在服务端算好，这里只负责摆放。
import type { WeekView } from "./api";

export const WEEKDAYS = ["一", "二", "三", "四", "五", "六", "日"];
export const WEEK_BADGES = [3, 5];
const CHECKIN_TURNS = 5;

// came：来过；today：今天还没算来过；open：没来或还没到
export type DayMark = "came" | "today" | "today-came" | "open";

export interface DayCell {
  label: string;
  mark: DayMark;
}

function daysBetween(from: string, to: string): number {
  return Math.round((Date.parse(`${to}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / 86_400_000);
}

export function weekCells(week: WeekView): DayCell[] {
  const todayIndex = daysBetween(week.week_start, week.today);
  return WEEKDAYS.map((label, i) => {
    const came = week.came[i];
    if (i === todayIndex) return { label, mark: came ? "today-came" : "today" };
    return { label, mark: came ? "came" : "open" };
  });
}

/** 只往前看下一枚徽章，不提没来的日子。 */
export function badgeHint(week: WeekView): string {
  if (week.next_badge === null) return "这周的徽章都拿到啦";
  return `再来 ${week.next_badge - week.days} 天拿周徽章`;
}

/** 今天还没算来过时，还差几轮（按轮数算，比 3 分钟更好懂）。 */
export function turnsToGo(week: WeekView): number {
  if (week.today_done) return 0;
  return Math.max(1, CHECKIN_TURNS - week.today_turns);
}
