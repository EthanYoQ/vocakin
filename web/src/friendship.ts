// 每日星星和好友等级的展示规则。门槛和点数都来自服务端，这里只决定画成什么样、配什么话。
import type { LevelView, StarKind } from "./api";

export const SEGMENTS = 10;

export const LEVEL_TITLE: Record<number, string> = {
  1: "新朋友",
  2: "熟朋友",
  3: "好朋友",
  4: "老朋友",
  5: "好搭档",
  6: "最佳拍档",
};

export const STAR_TITLE: Record<StarKind, string> = { speak: "开口星", long: "长句星", curious: "好奇星" };

/** 本级进度画成几格。各级跨度是 3 到 15 点，统一折成 10 格：有点数至少亮 1 格，没升级前最多 9 格，满级全亮 */
export function filledSegments(l: LevelView): number {
  if (l.next_at === null) return SEGMENTS;
  const got = l.points - l.floor;
  if (got <= 0) return 0;
  return Math.min(SEGMENTS - 1, Math.max(1, Math.floor((SEGMENTS * got) / (l.next_at - l.floor))));
}

export type Segment = "on" | "new" | "off";

/** 结算页的分段条：这次新增的格子单独标出来。升了级就把上一级的条补满，
 *  否则刚升级时新一级多半是 0 格，孩子看到的是一条空条 */
export function segments(before: LevelView, after: LevelView): Segment[] {
  const filled = after.level > before.level ? SEGMENTS : filledSegments(after);
  const kept = Math.min(filledSegments(before), filled);
  return Array.from({ length: SEGMENTS }, (_, i) => (i < kept ? "on" : i < filled ? "new" : "off"));
}

export const STORIES_PER_COMPANION = 5;

/** 进度条下面那句话。第 K 个小故事在升到 Lv(K+1) 时解锁，所以 Lv K 时等的是第 K 个。
 *  teller 是"听它讲"（首页）或"BengBeng 会讲"（结算页） */
export function nextStoryText(l: LevelView, name: string, teller = "听它讲"): string {
  if (l.next_at === null) return `${name} 的 ${STORIES_PER_COMPANION} 个小故事都讲给你听啦`;
  return `再 ${l.next_at - l.points} 颗星，${teller}第 ${l.level} 个小故事`;
}

export function starHint(kind: StarKind, name: string): string {
  switch (kind) {
    case "speak":
      return `下次多回答 ${name} 几句试试`;
    case "long":
      return "下次试着用一句长长的话讲讲你的事";
    case "curious":
      return `下次问 ${name} 一个问题试试`;
  }
}
