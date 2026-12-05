import { describe, expect, it } from "vitest";
import { type StuckEvent, type StuckState, initialStuck, nextDeadline, sayThisFor, stuckReducer } from "./stuck";

const S = 1000;
type Step = StuckEvent | ["tick", number];

// 按时间顺序喂事件；["tick", t] 模拟页面在 t 时刻的定时器到点
const run = (steps: Step[], from: StuckState = initialStuck) =>
  steps.reduce<StuckState>(
    (s, step) => stuckReducer(s, Array.isArray(step) ? { type: "tick", at: step[1] } : step),
    from,
  );

const greeted: Step[] = [
  { type: "botStarted", at: 0 },
  { type: "botStopped", at: 2 * S },
];

describe("卡住计时", () => {
  it("伙伴说完后孩子 6 秒不出声，出「可以这样说」", () => {
    expect(run([...greeted, ["tick", 7.9 * S]]).prompt).toBe("none");
    expect(run([...greeted, ["tick", 8 * S]]).prompt).toBe("stuck");
  });

  it("伙伴还没开过口时不计时", () => {
    const s = run([["tick", 200 * S]]);
    expect(s.prompt).toBe("none");
    expect(nextDeadline(s)).toBeNull();
  });

  it("从浏览器里最后一次听到伙伴的声音起算，而不是服务端说「说完了」的那一刻", () => {
    const s = run([...greeted, { type: "botAudible", at: 3.5 * S }]);
    expect(run([["tick", 8 * S]], s).prompt).toBe("none");
    expect(run([["tick", 9.5 * S]], s).prompt).toBe("stuck");
  });

  it("按着「等我想想」时不计时，松开后重新算满 6 秒", () => {
    const holding = run([...greeted, { type: "holdStarted", hold: "think", at: 3 * S }, ["tick", 60 * S]]);
    expect(holding.prompt).toBe("none");
    expect(nextDeadline(holding)).toBeNull();
    const released = run([{ type: "holdEnded", hold: "think", at: 60 * S }], holding);
    expect(run([["tick", 65 * S]], released).prompt).toBe("none");
    expect(run([["tick", 66 * S]], released).prompt).toBe("stuck");
  });

  it("孩子开口就不计时", () => {
    const s = run([...greeted, { type: "childStarted", at: 4 * S }, ["tick", 30 * S]]);
    expect(s.prompt).toBe("none");
  });

  it("孩子说了半句停住，从停下那一刻再算 6 秒", () => {
    const s = run([...greeted, { type: "childStarted", at: 4 * S }, { type: "childStopped", at: 5 * S }]);
    expect(run([["tick", 10.9 * S]], s).prompt).toBe("none");
    expect(run([["tick", 11 * S]], s).prompt).toBe("stuck");
  });

  it("伙伴又开始说话就不计时", () => {
    const s = run([...greeted, { type: "botStarted", at: 5 * S }, ["tick", 30 * S]]);
    expect(s.prompt).toBe("none");
    expect(nextDeadline(s)).toBeNull();
  });

  it("按住说话模式下孩子按着时不计时", () => {
    const s = run([...greeted, { type: "holdStarted", hold: "ptt", at: 4 * S }, ["tick", 30 * S]]);
    expect(s.prompt).toBe("none");
  });

  it("提示出现后孩子一开口就收起", () => {
    const stuck = run([...greeted, ["tick", 8 * S]]);
    expect(run([{ type: "childStarted", at: 9 * S }], stuck).prompt).toBe("none");
    expect(run([{ type: "holdStarted", hold: "ptt", at: 9 * S }], stuck).prompt).toBe("none");
  });

  it("提示出现后伙伴开口（比如孩子按了求助）也收起", () => {
    const stuck = run([...greeted, ["tick", 8 * S]]);
    expect(run([{ type: "botStarted", at: 9 * S }], stuck).prompt).toBe("none");
  });

  it("提示出现后按「等我想想」，提示留着给孩子看", () => {
    const stuck = run([...greeted, ["tick", 8 * S]]);
    expect(run([{ type: "holdStarted", hold: "think", at: 9 * S }], stuck).prompt).toBe("stuck");
  });

  it("90 秒都没出声，进入道别", () => {
    const stuck = run([...greeted, ["tick", 8 * S]]);
    expect(nextDeadline(stuck)).toBe(92 * S);
    expect(run([["tick", 91.9 * S]], stuck).prompt).toBe("stuck");
    expect(run([["tick", 92 * S]], stuck).prompt).toBe("away");
  });

  it("「等我想想」按着的时间不算进 90 秒", () => {
    const s = run([
      ...greeted,
      ["tick", 8 * S],
      { type: "holdStarted", hold: "think", at: 50 * S },
      ["tick", 140 * S],
      { type: "holdEnded", hold: "think", at: 140 * S },
      ["tick", 229 * S],
    ]);
    expect(s.prompt).toBe("stuck");
    expect(run([["tick", 230 * S]], s).prompt).toBe("away");
  });

  it("点屏幕上的句子说明孩子还在，90 秒从点的那一刻重新算", () => {
    const s = run([...greeted, ["tick", 8 * S], { type: "tapped", at: 80 * S }, ["tick", 92 * S]]);
    expect(s.prompt).toBe("stuck");
    expect(run([["tick", 170 * S]], s).prompt).toBe("away");
  });

  it("伙伴道别时孩子开口，会话留住、提示清掉", () => {
    const away = run([...greeted, ["tick", 8 * S], ["tick", 92 * S]]);
    const goodbye = run(
      [{ type: "botStarted", at: 93 * S }, { type: "botStopped", at: 95 * S }, ["tick", 300 * S]],
      away,
    );
    expect(goodbye.prompt).toBe("away");
    const back = run([{ type: "childStarted", at: 94 * S }], away);
    expect(back.prompt).toBe("none");
    expect(run([{ type: "childStopped", at: 96 * S }, ["tick", 102 * S]], back).prompt).toBe("stuck");
  });

  it("会话结束后清空", () => {
    const stuck = run([...greeted, ["tick", 8 * S]]);
    expect(stuckReducer(stuck, { type: "reset" })).toEqual(initialStuck);
  });
});

describe("可以这样说", () => {
  it("每个等级三句，都有一句回答是/否", () => {
    for (const level of ["L1", "L2", "L3", "L4", "L5", "L6"] as const) {
      const lines = sayThisFor(level);
      expect(lines).toHaveLength(3);
      expect(lines.some((l) => /^(Yes|No)\b/.test(l))).toBe(true);
    }
  });
});
