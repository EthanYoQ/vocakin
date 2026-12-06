// 伙伴语音音量 → 0..1 的张嘴幅度。纯计算，不碰 DOM 和音频，方便单测。

/** 低于这个 rms 当作没声音（句间停顿、静音底噪） */
const GATE = 0.004;
/** 峰值的最小值，避免极轻的声音被放大成大张嘴 */
const FLOOR = 0.02;
/** 峰值按时间衰减（毫秒级时间常数），和屏幕刷新率无关 */
const PEAK_DECAY_MS = 1500;
/** 平滑的时间常数：嘴型在开合之间会经过半张 */
const SMOOTH_MS = 40;
/** 开口说话这么久分析器还一点声音都没有，就认定分析器拿不到声音（例如浏览器不让音频上下文运行），改用节奏动画 */
const SILENT_FALLBACK_MS = 400;

/** 拿不到真实音量时的节奏动画 */
export const rhythm = (now: number) => Math.max(0, Math.sin(now / 90)) * 0.8;

export class Loudness {
  private peak = FLOOR;
  private level = 0;
  private speaking = false;
  private heard = false;
  private speakingMs = 0;

  /**
   * 每帧调用一次。rms 为 null 表示没有可用的分析器（没有语音轨道，或音频上下文没在运行）。
   * 峰值每句话重新计：上一句里的一声大笑不该压住下一句。
   */
  next(speaking: boolean, rms: number | null, dtMs: number, now: number): number {
    const dt = Math.min(Math.max(dtMs, 0), 100);
    let target = 0;
    if (!speaking) {
      this.speaking = false;
    } else {
      if (!this.speaking) {
        this.speaking = true;
        this.peak = FLOOR;
        this.heard = false;
        this.speakingMs = 0;
      }
      this.speakingMs += dt;
      if (rms !== null && rms >= GATE) this.heard = true;
      if (rms === null || (!this.heard && this.speakingMs > SILENT_FALLBACK_MS)) {
        target = rhythm(now);
      } else {
        this.peak = Math.max(rms, this.peak * Math.exp(-dt / PEAK_DECAY_MS), FLOOR);
        target = rms < GATE ? 0 : rms / this.peak;
      }
    }
    this.level += (target - this.level) * (1 - Math.exp(-dt / SMOOTH_MS));
    return this.level;
  }
}
