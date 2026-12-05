// 后端接口与类型。字段与 server/vocakin/app.py 的响应模型一一对应。

export type Provider = "openai" | "gemini";
export type TurnMode = "natural" | "push_to_talk";
export type Level = "L1" | "L2" | "L3" | "L4" | "L5" | "L6";
export const LEVELS: Level[] = ["L1", "L2", "L3", "L4", "L5", "L6"];
// default：还没定级，第一次聊天时定级；parent：家长设的；placement：定级闲聊给出的
export type LevelSource = "default" | "parent" | "placement";

export interface ChildView {
  id: number;
  nickname: string;
  grade: string;
  username: string;
  level: Level;
  level_source: LevelSource;
  persona_id: string | null;
  persona_name: string | null;
  provider: Provider;
  api_key_last4: string | null;
  daily_minutes_limit: number;
  turn_mode: TurnMode;
  /** 孩子想让伙伴怎么叫自己；还没说过就是 null，伙伴先用昵称并在开场问一句 */
  call_name: string | null;
}

export interface PersonaView {
  id: string;
  default_name: string;
  intro_line: string;
  suitable_levels: Level[];
}

export type TopicKind = "hook" | "persona" | "general";

/** 今日话题卡。开场说明不下发，开聊时只带 id */
export interface TopicView {
  id: string;
  kind: TopicKind;
  icon: string;
  title_zh: string;
  title_en: string;
}

export type CalendarKind = "practiced" | "made_up" | "missed";
export type EvidenceState = "independent" | "prompted" | "modelled";

export interface CheckinView {
  today: string;
  today_done: boolean;
  today_speaking_seconds: number;
  today_turns: number;
  streak: number;
  streak_at_risk: boolean;
  total_days: number;
  makeup_left_this_month: number;
  days: { day: string; kind: CalendarKind }[];
}

export interface SettlementView {
  session_id: number;
  checkin: CheckinView;
  analysis: "pending" | "ready" | "too_short";
  fun_card: { title: string; summary: string; kept: boolean } | null;
  highlight: string | null;
  hook: string | null;
}

export interface KeptCardView {
  session_id: number;
  day: string;
  title: string;
  summary: string;
}

export interface SkillRef {
  skill_id: string;
  name_zh: string;
}

// 家长周报：只有技能名和数字，没有任何聊天原文
export interface WeeklyView {
  week_start: string;
  partial: boolean;
  practice_days: number;
  total_minutes: number;
  speaking_minutes: number;
  english_ratio: number | null;
  questions: number;
  changes: (SkillRef & { before: EvidenceState | null; after: EvidenceState | null } & Record<EvidenceState, number>)[];
  watch: SkillRef[];
  next_focus: SkillRef[];
  reviews_retired: number;
  reviews_open: number;
}

export type Me = { role: "parent"; username: string } | { role: "child"; child: ChildView };

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

function detailText(detail: unknown, status: number): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return "填写的内容不符合要求，请检查后再试";
  return `请求失败（HTTP ${status}）`;
}

export async function api<T>(path: string, init: { method?: string; body?: unknown } = {}): Promise<T> {
  const res = await fetch(path, {
    method: init.method ?? (init.body === undefined ? "GET" : "POST"),
    headers: init.body === undefined ? undefined : { "Content-Type": "application/json" },
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
    credentials: "same-origin",
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new ApiError(res.status, detailText(data?.detail, res.status));
  return data as T;
}

export const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));
