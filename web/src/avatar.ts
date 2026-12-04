// 伙伴形象状态机。形象层只读这里的状态，不直接看对话事件。

export type AvatarState =
  | { kind: "idle" }
  | { kind: "listening"; holding: boolean } // holding：孩子按着"等我想想"
  | { kind: "thinking" }
  | { kind: "speaking" }
  | { kind: "encouraging" };

export type AvatarKind = AvatarState["kind"];

export type AvatarEvent =
  | { type: "userStartedSpeaking" }
  | { type: "userStoppedSpeaking" }
  | { type: "botStartedSpeaking" }
  | { type: "botStoppedSpeaking" }
  | { type: "helpPressed" }
  | { type: "thinkPressed" }
  | { type: "thinkReleased" }
  | { type: "sessionEnded" };

export const initialAvatar: AvatarState = { kind: "idle" };

export function avatarReducer(state: AvatarState, event: AvatarEvent): AvatarState {
  switch (event.type) {
    case "userStartedSpeaking":
      // 伙伴说话时孩子开口就是打断，形象立即转为倾听
      return state.kind === "listening" ? state : { kind: "listening", holding: false };
    case "userStoppedSpeaking":
      if (state.kind !== "listening" || state.holding) return state;
      return { kind: "thinking" };
    case "botStartedSpeaking":
      return { kind: "speaking" };
    case "botStoppedSpeaking":
      return state.kind === "speaking" ? { kind: "idle" } : state;
    case "helpPressed":
      return state.kind === "speaking" ? state : { kind: "encouraging" };
    case "thinkPressed":
      return { kind: "listening", holding: true };
    case "thinkReleased":
      return state.kind === "listening" && state.holding ? { kind: "listening", holding: false } : state;
    case "sessionEnded":
      return initialAvatar;
  }
}

export const AVATAR_LABELS: Record<AvatarKind, string> = {
  idle: "在等你",
  listening: "在听",
  thinking: "在想",
  speaking: "在说",
  encouraging: "加油",
};
