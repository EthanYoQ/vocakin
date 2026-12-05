import { BookHeart, ChevronLeft, ChevronRight, Eye, Star, Target, TrendingUp } from "lucide-react";
import { useEffect, useState } from "react";
import { api, type CheckinView, type EvidenceState, errorText, type ParentStarsView, type WeeklyView } from "../api";
import { calendarCells } from "../checkin";
import { LEVEL_TITLE, STAR_TITLE } from "../friendship";

const STATE_LABEL: Record<EvidenceState, string> = {
  independent: "独立说出",
  prompted: "提示后说出",
  modelled: "示范后复述",
};
const STATES: EvidenceState[] = ["independent", "prompted", "modelled"];

function shiftWeek(monday: string, weeks: number): string {
  const d = new Date(`${monday}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + 7 * weeks);
  return d.toISOString().slice(0, 10);
}

/** 一个孩子的周报、打卡日历、星星和伙伴。周报和打卡只有技能名和数字；星星带着孩子拿星时说的那句话。 */
export function ChildReport({ childId }: { childId: number }) {
  const [week, setWeek] = useState<string | null>(null);
  const [report, setReport] = useState<WeeklyView | null>(null);
  const [checkin, setCheckin] = useState<CheckinView | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    const query = week ? `?week=${week}` : "";
    api<WeeklyView>(`/api/children/${childId}/weekly${query}`).then(setReport, (e) => setError(errorText(e)));
  }, [childId, week]);
  useEffect(() => {
    api<CheckinView>(`/api/children/${childId}/checkin`).then(setCheckin, (e) => setError(errorText(e)));
  }, [childId]);

  if (error) return <p className="error">{error}</p>;
  if (!report || !checkin) return <p className="muted">周报加载中</p>;
  const isCurrent = report.partial;

  return (
    <div className="report stack">
      <div className="row">
        <h3 className="report-title">周报 · {report.week_start} 起</h3>
        {report.partial && <span className="tag">本周还没结束，周日 20:00 后算完整</span>}
        <span className="spacer" />
        <button className="ghost" onClick={() => setWeek(shiftWeek(report.week_start, -1))}>
          <ChevronLeft size={18} /> 上一周
        </button>
        <button className="ghost" disabled={isCurrent} onClick={() => setWeek(shiftWeek(report.week_start, 1))}>
          下一周 <ChevronRight size={18} />
        </button>
      </div>
      <div className="numbers">
        <Num label="练习天数" value={`${report.practice_days} 天`} />
        <Num label="总时长" value={`${report.total_minutes} 分钟`} />
        <Num label="孩子开口" value={`${report.speaking_minutes} 分钟`} />
        <Num label="英文占比" value={report.english_ratio === null ? "暂无" : `${Math.round(report.english_ratio * 100)}%`} />
        <Num label="主动提问" value={`${report.questions} 次`} />
        <Num label="待复测表达" value={`${report.reviews_open} 个（本周掌握 ${report.reviews_retired}）`} />
      </div>

      <h4>
        <TrendingUp size={18} /> 进步证据
      </h4>
      {report.changes.length === 0 ? (
        <p className="muted">这一周还没有微技能证据。</p>
      ) : (
        <table className="skills">
          <thead>
            <tr>
              <th>微技能</th>
              <th>之前</th>
              <th>现在</th>
              {STATES.map((s) => (
                <th key={s}>{STATE_LABEL[s]}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {report.changes.map((c) => (
              <tr key={c.skill_id}>
                <td>
                  {c.name_zh} <span className="muted">{c.skill_id}</span>
                </td>
                <td>{c.before ? <StateTag state={c.before} /> : <span className="muted">无记录</span>}</td>
                <td>{c.after ? <StateTag state={c.after} /> : <span className="muted">无记录</span>}</td>
                {STATES.map((s) => (
                  <td key={s}>{c[s]}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {report.watch.length > 0 && (
        <p>
          <Eye size={16} /> 仍需观察（本周证据不足 2 条）：{report.watch.map((s) => s.name_zh).join("、")}
        </p>
      )}
      <p>
        <Target size={16} /> 下周重点：{report.next_focus.map((s) => s.name_zh).join("、") || "继续自由聊天"}
      </p>

      <h4>打卡日历</h4>
      <p className="muted">
        连续 {checkin.streak} 天，累计 {checkin.total_days} 天，本月补签卡还剩 {checkin.makeup_left_this_month} 张
      </p>
      <div className="calendar">
        {calendarCells(checkin, 35).map((c) => (
          <div key={c.day} className={`cal-cell ${c.kind}`} title={c.day}>
            {Number(c.day.slice(8))}
          </div>
        ))}
      </div>
      <p className="legend">
        <span className="cal-cell practiced" /> 练过 <span className="cal-cell made_up" /> 补签
        <span className="cal-cell missed" /> 没练
      </p>
      <ChildStars childId={childId} />
    </div>
  );
}

/** 每天的星星和对应的那句话、每位伙伴的好友等级、已解锁小故事的全文。 */
function ChildStars({ childId }: { childId: number }) {
  const [view, setView] = useState<ParentStarsView | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    api<ParentStarsView>(`/api/children/${childId}/stars`).then(setView, (e) => setError(errorText(e)));
  }, [childId]);
  if (error) return <p className="error">{error}</p>;
  if (!view) return null;
  return (
    <>
      <h4>
        <Star size={18} /> 每日星星（最近 14 天）
      </h4>
      <p className="muted">每天最多 3 颗，不按聊天时长给。开口星：回答伙伴 5 次；长句星：自己说出一句长句；好奇星：主动问伙伴一个问题。</p>
      {view.days.length === 0 ? (
        <p className="muted">最近 14 天还没有拿到星星。</p>
      ) : (
        <ul className="star-days">
          {view.days.map((d) => (
            <li key={d.day}>
              <strong>{d.day}</strong>
              <ul>
                {d.stars.map((s) => (
                  <li key={s.kind}>
                    <span className="tag">{STAR_TITLE[s.kind]}</span>{" "}
                    {s.kind === "speak" ? `回答了 ${s.count} 次` : <q lang="en">{s.quote}</q>}
                    {s.persona_name && <span className="muted"> · 和 {s.persona_name}</span>}
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      )}
      <h4>
        <BookHeart size={18} /> 伙伴等级与小故事
      </h4>
      <div className="friend-rows">
        {view.friends.map((f) => (
          <div key={f.persona_id} className="friend-row">
            <p>
              <strong>{f.name}</strong> Lv{f.level} {LEVEL_TITLE[f.level]}，{f.points} 点
              {f.next_at === null ? "（已满级）" : `，再 ${f.next_at - f.points} 点升级`}，已解锁 {f.stories.length}/
              {f.story_total} 个小故事
            </p>
            {f.stories.map((s) => (
              <p key={s.level} className="story-line">
                <span className="tag">Lv{s.level}</span> <span lang="en">{s.en}</span>
                <br />
                <span className="muted">{s.zh}</span>
              </p>
            ))}
          </div>
        ))}
      </div>
    </>
  );
}

function Num({ label, value }: { label: string; value: string }) {
  return (
    <div className="num">
      <strong>{value}</strong>
      <span>{label}</span>
    </div>
  );
}

function StateTag({ state }: { state: EvidenceState }) {
  return <span className={`state ${state}`}>{STATE_LABEL[state]}</span>;
}
