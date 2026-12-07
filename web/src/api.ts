// 后端接口与类型。字段与 server/vocakin/app.py 的响应模型一一对应。

// seed：豆包实时，用服务器的火山 key；doubao：豆包三段式原型，家长页不提供
export type Provider = "openai" | "gemini" | "seed" | "doubao";
/** 家长自己填 key 的线路 */
export type KeyProvider = "openai" | "gemini";
/** OpenAI 线路的模型档位：standard 是 gpt-realtime-2.1，mini 是 gpt-realtime-2.1-mini，两档用同一个 key */
export type RealtimeTier = "standard" | "mini";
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
  /** 保存的 key 属于哪个厂商 */
  api_key_provider: Provider | null;
  realtime_tier: RealtimeTier;
  /** 能切过去的线路；豆包实时要服务器配了火山 key 才有 */
  available_providers: Provider[];
  daily_minutes_limit: number;
  turn_mode: TurnMode;
  /** 孩子想让伙伴怎么叫自己；还没说过就是 null，伙伴先用昵称并在开场问一句 */
  call_name: string | null;
  /** 深夜时段（孩子时区，HH:MM）。关掉时时间还留着 */
  quiet_on: boolean;
  quiet_start: string;
  quiet_end: string;
}

export interface PersonaView {
  id: string;
  default_name: string;
  intro_line: string;
  suitable_levels: Level[];
}

export interface VoiceOption {
  id: string;
  /** 给家长看的中文简短描述 */
  label: string;
}

/** 家长页「伙伴声音」：孩子当前线路可选的音色和每个伙伴正在用的音色 */
export interface VoicesView {
  provider: Provider;
  options: VoiceOption[];
  companions: { persona_id: string; name: string; default_voice: string; voice: string }[];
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

export type EvidenceState = "independent" | "prompted" | "modelled";

/** 一周（周一起）来了哪几天。来了一天 = 当天开口约 3 分钟或 5 轮 */
export interface WeekView {
  week_start: string;
  today: string;
  /** 周一到周日 */
  came: boolean[];
  days: number;
  today_done: boolean;
  today_speaking_seconds: number;
  today_turns: number;
  /** 已拿到的周徽章：来满 3 天、5 天 */
  badges: number[];
  /** 下一枚徽章要来满几天，都拿到了是 null */
  next_badge: number | null;
}

export type StarKind = "speak" | "long" | "curious";
export const STAR_KINDS: StarKind[] = ["speak", "long", "curious"];

/** 好友等级。等级由点数（这位伙伴名下的星星数）算出，永不下降 */
export interface LevelView {
  level: number;
  points: number;
  /** 本级起点 */
  floor: number;
  /** 下一级门槛，满级是 null */
  next_at: number | null;
}

export interface StoryView {
  level: number;
  en: string;
  zh: string;
}

/** 一位伙伴的等级和已解锁的小故事（没解锁的不下发） */
export interface FriendView extends LevelView {
  persona_id: string;
  name: string;
  story_total: number;
  stories: StoryView[];
}

export interface StarView {
  kind: StarKind;
  earned: boolean;
  /** 这次聊天拿到的 */
  new: boolean;
  quote: string | null;
  count: number | null;
}

export interface SettlementView {
  session_id: number;
  week: WeekView;
  analysis: "pending" | "ready" | "too_short";
  fun_card: { title: string; summary: string; kept: boolean } | null;
  highlight: string | null;
  hook: string | null;
  /** 这次聊天的伙伴，不一定是现在选的伙伴 */
  persona_id: string | null;
  english_turns: number;
  /** 固定三颗：开口、长句、好奇 */
  stars: StarView[];
  /** 这次聊天之前，当天三颗就已经齐了 */
  stars_full_before: boolean;
  friendship: { persona_id: string; name: string; before: LevelView; after: LevelView } | null;
}

export interface MyStarsView {
  today: StarKind[];
  friends: FriendView[];
}

export interface ParentStarsView {
  days: { day: string; stars: { kind: StarKind; persona_name: string | null; quote: string | null; count: number | null }[] }[];
  friends: FriendView[];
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
