import { Star } from "lucide-react";
import { STAR_KINDS, type FriendView, type StarKind } from "./api";
import { filledSegments, LEVEL_TITLE, nextStoryText, type Segment } from "./friendship";

/** 今天的三颗星：拿到的实心，没拿到的空心。只说拿到几颗，不说还差什么 */
export function TodayStars({ earned, size, className }: { earned: StarKind[]; size: number; className?: string }) {
  const got = STAR_KINDS.filter((k) => earned.includes(k)).length;
  return (
    <div className={`today-stars ${className ?? ""}`} role="img" aria-label={`今天拿到 ${got} 颗星，共 3 颗`}>
      {STAR_KINDS.map((k, i) => (
        <Star key={k} size={size} strokeWidth={1.8} className={i < got ? "on" : "off"} />
      ))}
    </div>
  );
}

export function SegmentBar({ cells, className }: { cells: Segment[]; className?: string }) {
  const done = cells.filter((c) => c !== "off").length;
  return (
    <div className={`seg-bar ${className ?? ""}`} role="img" aria-label={`好友进度 ${done}/${cells.length}`}>
      {cells.map((c, i) => (
        <i key={i} className={c} style={{ animationDelay: c === "new" ? `${1.6 + i * 0.08}s` : undefined }} />
      ))}
    </div>
  );
}

/** 舞台上伙伴名字下面的好友等级：Lv 徽章、称号、10 格进度、下一个小故事还差几颗星 */
export function FriendBadge({ friend }: { friend: FriendView }) {
  const filled = filledSegments(friend);
  const cells: Segment[] = Array.from({ length: 10 }, (_, i) => (i < filled ? "on" : "off"));
  const next = nextStoryText(friend, friend.name);
  return (
    <div className="friend-badge">
      <div className="friend-level">
        <span className="lv" lang="en">
          Lv {friend.level}
        </span>
        <span className="friend-title">{LEVEL_TITLE[friend.level]}</span>
        <span className="friend-next wide-only">· {next}</span>
      </div>
      <SegmentBar cells={cells} />
      <span className="friend-next narrow-only">{next}</span>
    </div>
  );
}
