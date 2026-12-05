// 卡住计时：伙伴的话在浏览器里播完后，孩子一直不出声，就在屏幕上给「可以这样说」；再久就让伙伴道别并暂停会话。
// 纯函数，时间由调用方传入（毫秒），页面只负责把 pipecat 事件喂进来、在 nextDeadline 到点时喂 tick。

import type { Level } from "./api";

// 初值，凭设计稿估的。要用真实孩子的录音（伙伴问完到孩子开口的停顿分布）再调
export const STUCK_AFTER_MS = 6_000;
export const AWAY_AFTER_MS = 90_000;

/** 浏览器里测到的伙伴音量高于它，就当伙伴还在出声 */
export const BOT_AUDIBLE_LEVEL = 0.02;

/** 这些情况下孩子不是卡住了，不计时 */
export type Busy = "companion" | "child" | "think" | "ptt";

export type Prompt = "none" | "stuck" | "away";

export interface StuckState {
  busy: ReadonlySet<Busy>;
  /** 从这一刻起算安静；null 表示还没有要等孩子回答的话（伙伴还没开过口） */
  quietSince: number | null;
  prompt: Prompt;
}

export type StuckEvent =
  | { type: "botStarted"; at: number }
  | { type: "botStopped"; at: number }
  /** 浏览器端仍能听到伙伴的声音：服务端说「说完了」时音频可能还在浏览器里播 */
  | { type: "botAudible"; at: number }
  | { type: "childStarted"; at: number }
  | { type: "childStopped"; at: number }
  | { type: "holdStarted"; hold: "think" | "ptt"; at: number }
  | { type: "holdEnded"; hold: "think" | "ptt"; at: number }
  /** 孩子点了屏幕上的句子：人还在，推迟 90 秒的暂停，但提示不收 */
  | { type: "tapped"; at: number }
  | { type: "tick"; at: number }
  | { type: "reset" };

export const initialStuck: StuckState = { busy: new Set(), quietSince: null, prompt: "none" };

const withBusy = (busy: ReadonlySet<Busy>, add: Busy) => new Set(busy).add(add);
const withoutBusy = (busy: ReadonlySet<Busy>, drop: Busy) => {
  const next = new Set(busy);
  next.delete(drop);
  return next;
};

export function stuckReducer(state: StuckState, event: StuckEvent): StuckState {
  if (event.type === "reset") return initialStuck;
  // 伙伴已经在道别，接下来就暂停；只有孩子开口或按住按钮能把会话留住
  if (state.prompt === "away") {
    if (event.type === "childStarted") return { busy: new Set<Busy>(["child"]), quietSince: null, prompt: "none" };
    if (event.type === "holdStarted") return { busy: new Set<Busy>([event.hold]), quietSince: null, prompt: "none" };
    return state;
  }
  switch (event.type) {
    case "botStarted":
      return { ...state, busy: withBusy(state.busy, "companion"), prompt: "none" };
    case "botStopped":
      return { ...state, busy: withoutBusy(state.busy, "companion"), quietSince: event.at };
    case "botAudible":
      // 伙伴还在说时音量事件很密，原样返回让页面不必每次重渲染
      if (state.busy.size || state.quietSince === null || state.prompt !== "none") return state;
      return { ...state, quietSince: event.at };
    case "childStarted":
      return { ...state, busy: withBusy(state.busy, "child"), prompt: "none" };
    case "childStopped":
      // 孩子说了半句停住，伙伴还在等她说完，这也是卡住
      return { ...state, busy: withoutBusy(state.busy, "child"), quietSince: event.at };
    case "holdStarted":
      // 按着「等我想想」时孩子可能正看着提示想，提示不收；按住说话就是开口了
      return { ...state, busy: withBusy(state.busy, event.hold), prompt: event.hold === "ptt" ? "none" : state.prompt };
    case "holdEnded":
      return { ...state, busy: withoutBusy(state.busy, event.hold), quietSince: event.at };
    case "tapped":
      return state.quietSince === null ? state : { ...state, quietSince: event.at };
    case "tick": {
      if (state.busy.size || state.quietSince === null) return state;
      const quiet = event.at - state.quietSince;
      if (quiet >= AWAY_AFTER_MS) return { ...state, prompt: "away" };
      if (quiet >= STUCK_AFTER_MS && state.prompt === "none") return { ...state, prompt: "stuck" };
      return state;
    }
  }
}

/** 下一次需要 tick 的时刻；null 表示现在不计时 */
export function nextDeadline(state: StuckState): number | null {
  if (state.busy.size || state.quietSince === null || state.prompt === "away") return null;
  return state.quietSince + (state.prompt === "none" ? STUCK_AFTER_MS : AWAY_AFTER_MS);
}

// 第一版用固定的通用句，不让模型出参考答案（那是后续实验）。每级三句，其中一句回答是/否问题
const SAY_THIS: Record<"easy" | "middle" | "more", readonly string[]> = {
  easy: ["Yes, I do.", "I don't know.", "Again, please."],
  middle: ["Yes, I do.", "I don't know yet.", "Can you say it again?"],
  more: ["Yes, I think so.", "Let me think.", "Can you say it again?"],
};

export function sayThisFor(level: Level): readonly string[] {
  if (level === "L1") return SAY_THIS.easy;
  if (level === "L2") return SAY_THIS.middle;
  return SAY_THIS.more;
}
