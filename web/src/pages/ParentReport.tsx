import { ChevronLeft, ChevronRight, Eye, Target, TrendingUp } from "lucide-react";
import { useEffect, useState } from "react";
import { api, type CheckinView, type EvidenceState, errorText, type WeeklyView } from "../api";
import { calendarCells } from "../checkin";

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

/** 一个孩子的周报和打卡日历。接口只给技能名和数字，没有聊天原文。 */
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
    </div>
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
