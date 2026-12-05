import { Medal } from "lucide-react";
import type { ReactNode } from "react";
import type { WeekView } from "./api";
import { badgeHint, WEEK_BADGES, weekCells } from "./week";

/** 首页舞台右上的七个小圆点，一到日，来过的深色，今天黄底 */
export function WeekDots({ week }: { week: WeekView }) {
  return (
    <div className="week-dots" role="img" aria-label={`本周来了 ${week.days} 天`}>
      {weekCells(week).map((c) => (
        <span key={c.label} className={c.mark}>
          {c.label}
        </span>
      ))}
    </div>
  );
}

/** 「我的」和结算页的本周块：来了几天、七个格子、两枚周徽章 */
export function WeekBlock({ week, note }: { week: WeekView; note?: ReactNode }) {
  return (
    <section className="week-block">
      <div className="week-block-head">
        <h2>这周来了 {week.days} 天</h2>
        <span>{badgeHint(week)}</span>
      </div>
      <div className="week-cells">
        {weekCells(week).map((c) => (
          <span key={c.label} className={c.mark}>
            {c.label}
          </span>
        ))}
      </div>
      <div className="week-badges">
        {WEEK_BADGES.map((n) => {
          const got = week.badges.includes(n);
          return (
            <span key={n} className={got ? "got" : ""} aria-label={got ? `拿到了来满 ${n} 天的周徽章` : `来满 ${n} 天的周徽章`}>
              <Medal size={18} strokeWidth={2.25} />
              {n} 天徽章
            </span>
          );
        })}
      </div>
      {note && <p className="week-note">{note}</p>}
    </section>
  );
}
