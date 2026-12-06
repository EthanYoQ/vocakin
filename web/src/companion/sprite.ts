// 2D 伙伴舞台：一张抠好背景的底图，嘴和眼睛各叠一层局部帧，按伙伴语音的音量换嘴型。
// 和 React 无关；组件只负责创建、传状态和销毁。每帧直接改 DOM，不触发 React 渲染。

import type { AvatarKind } from "../avatar";
import { Loudness } from "./loudness";
import type { SpriteRig } from "./registry";

type Mouth = "closed" | "mouth_mid" | "mouth_open" | "mouth_o";
type Eyes = "open" | "eyes_closed" | "eyes_happy";
const MOUTHS = ["mouth_mid", "mouth_open", "mouth_o"] as const;
const EYES = ["eyes_closed", "eyes_happy"] as const;

/** 嘴型至少保持这么久，避免每帧抖动 */
const MOUTH_HOLD_MS = 90;
const BLINK_MS = 130;
const CHEER_MS = 1400;

export class SpriteStage {
  private root: HTMLDivElement;
  private layers = new Map<string, HTMLImageElement>();
  private raf = 0;
  private mode: AvatarKind = "idle";
  private mouth: Mouth = "closed";
  private mouthUntil = 0;
  private blinkAt = performance.now() + 1500;
  private cheerUntil = 0;
  private lean = 0;
  private loud = new Loudness();
  private lastFrame = performance.now();
  private reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  private ctx: AudioContext | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private analyser: AnalyserNode | null = null;
  private samples = new Float32Array(512);
  private trackId = "";

  constructor(host: HTMLElement, private rig: SpriteRig) {
    this.root = document.createElement("div");
    this.root.className = "sprite-stage";
    const base = this.img("base", null);
    base.classList.add("sprite-base");
    for (const k of MOUTHS) this.img(k, rig.mouth);
    for (const k of EYES) this.img(k, rig.eyes);
    host.appendChild(this.root);
    this.raf = requestAnimationFrame(this.frame);
  }

  /** 每层都按底图的像素坐标摆放，换算成百分比，舞台多大都对得上 */
  private img(name: string, box: readonly [number, number, number, number] | null) {
    const el = document.createElement("img");
    el.src = `${this.rig.dir}${name}.webp`;
    el.alt = "";
    el.decoding = "async";
    if (box) {
      const s = this.rig.size;
      Object.assign(el.style, {
        left: `${(box[0] / s) * 100}%`,
        top: `${(box[1] / s) * 100}%`,
        width: `${(box[2] / s) * 100}%`,
        height: `${(box[3] / s) * 100}%`,
        opacity: "0",
      });
    }
    this.root.appendChild(el);
    this.layers.set(name, el);
    return el;
  }

  /** 所有帧都下载好再显示，避免第一次张嘴时闪一下空白 */
  ready(): Promise<void> {
    return Promise.all([...this.layers.values()].map((el) => el.decode())).then(() => {});
  }

  setMode(mode: AvatarKind) {
    if (mode === this.mode) return;
    if (mode === "encouraging") this.cheer();
    this.mode = mode;
  }

  /** 2D 狗不能挥爪，打招呼改成眯眼笑一下 */
  wave() {
    this.cheer();
  }

  cheer(ms = CHEER_MS) {
    this.cheerUntil = performance.now() + ms;
  }

  /** 接上伙伴的语音轨道。没有轨道（例如备用线路没给出轨道）时，说话状态改用节奏动画 */
  setVoice(track: MediaStreamTrack | null) {
    if ((track?.id ?? "") === this.trackId) return;
    this.trackId = track?.id ?? "";
    this.source?.disconnect();
    this.source = null;
    if (!track) return;
    this.ctx ??= new AudioContext();
    this.analyser ??= new AnalyserNode(this.ctx, { fftSize: 512 });
    void this.ctx.resume().catch(() => {});
    // 只做分析，不接到扬声器；声音由页面上的 <audio> 元素播放
    this.source = this.ctx.createMediaStreamSource(new MediaStream([track]));
    this.source.connect(this.analyser);
  }

  dispose() {
    cancelAnimationFrame(this.raf);
    this.source?.disconnect();
    void this.ctx?.close().catch(() => {});
    this.root.remove();
  }

  /** 分析器当前的 rms；没有分析器或音频上下文没在运行时返回 null，交给节奏动画 */
  private rms(): number | null {
    if (!this.analyser || !this.source || !this.ctx) return null;
    if (this.ctx.state !== "running") {
      // 有的浏览器不在点击里创建的音频上下文会停着，每次说话时再试着恢复
      void this.ctx.resume().catch(() => {});
      return null;
    }
    this.analyser.getFloatTimeDomainData(this.samples);
    let sum = 0;
    for (const x of this.samples) sum += x * x;
    return Math.sqrt(sum / this.samples.length);
  }

  private pickMouth(level: number): Mouth {
    if (level < 0.2) return "closed";
    if (level > 0.7) return "mouth_open";
    // 中等音量里偶尔用圆口，看起来不像只会一开一合
    return Math.random() < 0.18 ? "mouth_o" : "mouth_mid";
  }

  private show<K extends string>(names: readonly K[], current: string) {
    for (const k of names) this.layers.get(k)!.style.opacity = k === current ? "1" : "0";
  }

  private frame = (now: number) => {
    this.raf = requestAnimationFrame(this.frame);

    const speaking = this.mode === "speaking";
    const level = this.loud.next(speaking, speaking ? this.rms() : null, now - this.lastFrame, now);
    this.lastFrame = now;
    if (now >= this.mouthUntil) {
      const next = this.pickMouth(level);
      if (next !== this.mouth) {
        this.mouth = next;
        this.mouthUntil = now + MOUTH_HOLD_MS;
      }
    }
    this.show(MOUTHS, this.mouth);

    if (now > this.blinkAt + BLINK_MS) this.blinkAt = now + 2600 + Math.random() * 3200;
    const eyes: Eyes =
      now < this.cheerUntil ? "eyes_happy" : now >= this.blinkAt ? "eyes_closed" : "open";
    this.show(EYES, eyes);

    if (this.reduced) return;
    // 呼吸起伏；说话时头轻点，想事情时歪头，听的时候往前凑一点
    const t = now / 1000;
    const breathe = Math.sin(t * 1.4) * 0.006;
    const tilt =
      this.mode === "thinking" ? -3 + Math.sin(t * 0.8) * 0.6
      : this.mode === "speaking" ? Math.sin(t * 7) * 0.7 * Math.min(1, level + 0.2)
      : Math.sin(t * 0.5) * 0.8;
    this.lean += ((this.mode === "listening" ? 0.02 : 0) - this.lean) * 0.08;
    this.root.style.transform = `translateY(${Math.sin(t * 1.4) * -2}px) rotate(${tilt.toFixed(2)}deg) scale(${(1 + breathe + this.lean).toFixed(4)})`;
  };
}
