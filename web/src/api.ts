// 后端接口与类型。字段与 server/vocakin/app.py 的响应模型一一对应。

export type Provider = "openai" | "gemini";
export type TurnMode = "natural" | "push_to_talk";
export type Level = "L1" | "L2" | "L3" | "L4" | "L5" | "L6";
export const LEVELS: Level[] = ["L1", "L2", "L3", "L4", "L5", "L6"];

export interface ChildView {
  id: number;
  nickname: string;
  grade: string;
  username: string;
  level: Level;
  persona_id: string | null;
  persona_name: string | null;
  provider: Provider;
  api_key_last4: string | null;
  daily_minutes_limit: number;
  turn_mode: TurnMode;
}

export interface PersonaView {
  id: string;
  default_name: string;
  intro_line: string;
  suitable_levels: Level[];
  avatar_set: Record<string, string>;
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
