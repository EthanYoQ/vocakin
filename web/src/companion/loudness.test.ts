import { describe, expect, it } from "vitest";
import { Loudness } from "./loudness";

const OPEN = 0.2;

/** 类似说话的音量起伏：音节约 5 次每秒，偶尔一个短停顿 */
const speech = (t: number, gain: number) => {
  const syllable = Math.max(0, Math.sin((t / 1000) * Math.PI * 5));
  const pause = Math.floor(t / 700) % 5 === 4 ? 0 : 1;
  return gain * (0.01 + 0.09 * syllable) * pause;
};

/** 按给定帧率喂一段，返回这段里有声音的帧中张嘴的比例 */
function feed(l: Loudness, ms: number, fps: number, rmsAt: (t: number) => number | null, speaking = true, t0 = 0) {
  const dt = 1000 / fps;
  let voiced = 0;
  let open = 0;
  for (let t = t0; t < t0 + ms; t += dt) {
    const rms = rmsAt(t - t0);
    const level = l.next(speaking, rms, dt, t);
    if (speaking && (rms === null || rms === 0 || rms > 0.02)) {
      voiced++;
      if (level >= OPEN) open++;
    }
  }
  return voiced ? open / voiced : 0;
}

describe("Loudness", () => {
  it("说话时大部分音节张嘴", () => {
    expect(feed(new Loudness(), 4000, 60, (t) => speech(t, 1))).toBeGreaterThan(0.6);
  });

  it("上一句很响，下一句轻声说也照样张嘴", () => {
    const l = new Loudness();
    feed(l, 3000, 60, (t) => speech(t, 3));
    feed(l, 2000, 60, () => 0, false, 3000);
    const after = feed(l, 4000, 60, (t) => speech(t, 0.3), true, 5000);
    const fresh = feed(new Loudness(), 4000, 60, (t) => speech(t, 0.3));
    expect(after).toBeGreaterThan(0.5);
    expect(Math.abs(after - fresh)).toBeLessThan(0.02);
  });

  it("分析器一直读到静音（浏览器没让音频跑起来）时，改用节奏动画张嘴", () => {
    expect(feed(new Loudness(), 3000, 60, () => 0)).toBeGreaterThan(0.3);
  });

  it("没有分析器时用节奏动画", () => {
    expect(feed(new Loudness(), 3000, 60, () => null)).toBeGreaterThan(0.3);
  });

  it("60 和 120 帧每秒的屏幕上嘴型幅度一致", () => {
    const a = feed(new Loudness(), 4000, 60, (t) => speech(t, 1));
    const b = feed(new Loudness(), 4000, 120, (t) => speech(t, 1));
    expect(Math.abs(a - b)).toBeLessThan(0.08);
  });

  it("不说话时嘴合上", () => {
    const l = new Loudness();
    feed(l, 2000, 60, (t) => speech(t, 1));
    feed(l, 500, 60, () => 0.05, false, 2000);
    expect(l.next(false, null, 16, 2600)).toBeLessThan(0.01);
  });
});
