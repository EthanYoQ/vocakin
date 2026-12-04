import { describe, expect, it } from "vitest";
import { type AvatarEvent, type AvatarState, avatarReducer, initialAvatar } from "./avatar";

const run = (events: AvatarEvent["type"][], from: AvatarState = initialAvatar) =>
  events.reduce<AvatarState>((s, type) => avatarReducer(s, { type } as AvatarEvent), from);

describe("avatarReducer", () => {
  it("走完一轮正常对话：听 → 想 → 说 → 待机", () => {
    expect(run(["userStartedSpeaking"])).toEqual({ kind: "listening", holding: false });
    expect(run(["userStartedSpeaking", "userStoppedSpeaking"])).toEqual({ kind: "thinking" });
    expect(run(["userStartedSpeaking", "userStoppedSpeaking", "botStartedSpeaking"])).toEqual({ kind: "speaking" });
    expect(run(["userStartedSpeaking", "userStoppedSpeaking", "botStartedSpeaking", "botStoppedSpeaking"])).toEqual(
      initialAvatar,
    );
  });

  it("伙伴说话时孩子开口，立即转为倾听", () => {
    expect(run(["botStartedSpeaking", "userStartedSpeaking"])).toEqual({ kind: "listening", holding: false });
  });

  it("按住等我想想时，孩子停顿不会进入思考", () => {
    expect(run(["thinkPressed", "userStartedSpeaking", "userStoppedSpeaking"])).toEqual({
      kind: "listening",
      holding: true,
    });
    expect(run(["thinkPressed", "thinkReleased", "userStoppedSpeaking"])).toEqual({ kind: "thinking" });
  });

  it("求助进入鼓励，伙伴开口或孩子开口时离开", () => {
    expect(run(["helpPressed"])).toEqual({ kind: "encouraging" });
    expect(run(["helpPressed", "botStartedSpeaking"])).toEqual({ kind: "speaking" });
    expect(run(["helpPressed", "userStartedSpeaking"])).toEqual({ kind: "listening", holding: false });
  });

  it("伙伴说话时按求助不打断说话状态", () => {
    expect(run(["botStartedSpeaking", "helpPressed"])).toEqual({ kind: "speaking" });
  });

  it("不相干的停止事件不改变状态", () => {
    expect(run(["botStoppedSpeaking"])).toEqual(initialAvatar);
    expect(run(["helpPressed", "userStoppedSpeaking"])).toEqual({ kind: "encouraging" });
    expect(run(["thinkReleased"])).toEqual(initialAvatar);
  });

  it("会话结束回到待机", () => {
    expect(run(["thinkPressed", "sessionEnded"])).toEqual(initialAvatar);
  });
});
