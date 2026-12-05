// 3D 伙伴舞台：three.js 渲染 GLB，HeadAudio 从伙伴的语音轨道实时识别口型，驱动同名 morph target。
// 和 React 无关；组件只负责创建、传状态和销毁。

import { HeadAudio } from "@met4citizen/headaudio/dist/headaudio.min.mjs";
import * as THREE from "three";
import { RoomEnvironment } from "three/examples/jsm/environments/RoomEnvironment.js";
import { DRACOLoader } from "three/examples/jsm/loaders/DRACOLoader.js";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import type { AvatarKind } from "../avatar";
import type { CompanionRig } from "./registry";

const VISEMES = ["sil", "PP", "FF", "TH", "DD", "kk", "CH", "SS", "nn", "RR", "aa", "E", "I", "O", "U"].map(
  (v) => `viseme_${v}`,
);
const BONES = [
  "Hips", "Chest", "Neck", "Head", "RightArm", "RightForeArm", "LeftEye", "RightEye", "Tail1", "Tail2", "Tail3",
] as const;
type BoneName = (typeof BONES)[number];

interface Mood {
  mouthSmile: number;
  browInnerUp: number;
  browDown: number;
}
const MOODS: Record<AvatarKind, Mood> = {
  idle: { mouthSmile: 0.6, browInnerUp: 0.15, browDown: 0 },
  listening: { mouthSmile: 0.5, browInnerUp: 0.3, browDown: 0 },
  thinking: { mouthSmile: 0.15, browInnerUp: 0, browDown: 0.4 },
  speaking: { mouthSmile: 0.55, browInnerUp: 0.15, browDown: 0 },
  encouraging: { mouthSmile: 0.9, browInnerUp: 0.4, browDown: 0 },
};

const lerp = (a: number, b: number, k: number) => a + (b - a) * k;
const easeOut = (x: number) => 1 - (1 - x) ** 3;
const deg = THREE.MathUtils.degToRad;

const draco = new DRACOLoader().setDecoderPath("/draco/");

export class CompanionStage {
  private renderer: THREE.WebGLRenderer;
  private scene = new THREE.Scene();
  private camera = new THREE.PerspectiveCamera(26, 1, 0.01, 100);
  private avatar: THREE.Object3D;
  private morphMeshes: THREE.Mesh[] = [];
  private bones = new Map<BoneName, { bone: THREE.Object3D; rest: THREE.Quaternion }>();
  private resizeObserver: ResizeObserver;
  private raf = 0;
  private disposed = false;

  private mode: AvatarKind = "idle";
  private mood: Mood = { ...MOODS.idle };
  private mouth = new Map<string, number>();
  private vis = new Map<string, number>();
  private energy = 0;
  private blink = 0;
  private nextBlink = 1200;
  private look = { x: 0, y: 0 };
  private lookTarget = { x: 0, y: 0 };
  private nextLook = 800;
  private waveAt = 0;
  private laugh = 0;
  private laughUntil = 0;
  private last = 0;

  private ctx: AudioContext | null = null;
  private lips: HeadAudio | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private analyser: AnalyserNode | null = null;
  private level = new Float32Array(512);
  private trackId = "";
  private tmpQ = new THREE.Quaternion();
  private tmpE = new THREE.Euler();

  private constructor(private host: HTMLElement, private rig: CompanionRig, gltfScene: THREE.Object3D) {
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    this.renderer.setPixelRatio(Math.min(2, window.devicePixelRatio));
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.05;
    host.appendChild(this.renderer.domElement);

    const pmrem = new THREE.PMREMGenerator(this.renderer);
    this.scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
    pmrem.dispose();
    const key = new THREE.DirectionalLight(0xfff1dd, 1.6);
    key.position.set(1.5, 2.5, 3);
    const rim = new THREE.DirectionalLight(0xffd9b0, 0.9);
    rim.position.set(-2, 1.5, -2);
    this.scene.add(key, rim, new THREE.HemisphereLight(0xfff6ea, 0xd8bfa0, 0.6));

    this.avatar = gltfScene;
    this.scene.add(this.avatar);
    this.avatar.traverse((o) => {
      const mesh = o as THREE.Mesh;
      if (mesh.isMesh) mesh.frustumCulled = false;
      if (mesh.morphTargetDictionary) this.morphMeshes.push(mesh);
    });
    for (const name of BONES) {
      const bone = this.avatar.getObjectByName(name);
      if (bone) this.bones.set(name, { bone, rest: bone.quaternion.clone() });
    }

    this.resizeObserver = new ResizeObserver(() => this.resize());
    this.resizeObserver.observe(host);
    this.resize();
    this.raf = requestAnimationFrame(this.frame);
  }

  static async create(host: HTMLElement, rig: CompanionRig): Promise<CompanionStage> {
    const gltf = await new GLTFLoader().setDRACOLoader(draco).loadAsync(rig.model);
    return new CompanionStage(host, rig, gltf.scene);
  }

  setMode(mode: AvatarKind) {
    if (mode === this.mode) return;
    if (mode === "encouraging") this.cheer();
    this.mode = mode;
    // 切到说话和倾听时把视线拉回孩子
    if (mode === "speaking" || mode === "listening") this.lookTarget = { x: 0, y: 0 };
    this.nextLook = 600;
  }

  wave() {
    this.waveAt = performance.now();
  }

  /** 闭眼笑一下。笑眼是线性闭合的形变，半开时像斜眼，所以只在短时间内整段播放 */
  cheer(ms = 1400) {
    this.laughUntil = performance.now() + ms;
  }

  /** 接上伙伴的语音轨道。没有轨道（例如备用线路没给出轨道）时，说话状态改用节奏动画 */
  setVoice(track: MediaStreamTrack | null) {
    if ((track?.id ?? "") === this.trackId) return;
    this.trackId = track?.id ?? "";
    this.source?.disconnect();
    this.source = null;
    if (!track) return;
    void this.attach(track);
  }

  private async attach(track: MediaStreamTrack) {
    if (!this.ctx) {
      this.ctx = new AudioContext();
      await this.ctx.audioWorklet.addModule("/headaudio/headworklet.min.mjs");
      const lips = new HeadAudio(this.ctx, { visemeMinMs: 90 });
      await lips.loadModel("/headaudio/model-en-mixed.bin");
      lips.onvalue = (k, v) => this.vis.set(k, v);
      this.lips = lips;
      this.analyser = new AnalyserNode(this.ctx, { fftSize: 512 });
    }
    if (this.disposed || track.id !== this.trackId) return;
    await this.ctx.resume().catch(() => {});
    // 只做分析，不接到扬声器；声音由页面上的 <audio> 元素播放
    this.source = this.ctx.createMediaStreamSource(new MediaStream([track]));
    this.source.connect(this.lips!);
    this.source.connect(this.analyser!);
  }

  dispose() {
    this.disposed = true;
    cancelAnimationFrame(this.raf);
    this.resizeObserver.disconnect();
    this.source?.disconnect();
    void this.ctx?.close().catch(() => {});
    this.avatar.traverse((o) => {
      const mesh = o as THREE.Mesh;
      if (!mesh.isMesh) return;
      mesh.geometry.dispose();
      for (const m of [mesh.material].flat()) {
        for (const v of Object.values(m)) if (v instanceof THREE.Texture) v.dispose();
        m.dispose();
      }
    });
    this.scene.environment?.dispose();
    this.renderer.dispose();
    this.renderer.domElement.remove();
  }

  private resize() {
    const { clientWidth: w, clientHeight: h } = this.host;
    if (!w || !h) return;
    this.renderer.setSize(w, h);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.frameCamera();
  }

  // 像视频通话：头顶到腰（狗到胸口）占满画面，人物略偏上
  private frameCamera() {
    this.avatar.updateMatrixWorld(true);
    const bottom = new THREE.Vector3();
    this.bones.get(this.rig.frameBottom)?.bone.getWorldPosition(bottom);
    const box = new THREE.Box3().setFromObject(this.avatar);
    const top = box.max.y + 0.01;
    const span = (top - bottom.y) * 1.12;
    const focusY = bottom.y + (top - bottom.y) / 2 - span * 0.06;
    const half = Math.tan(deg(this.camera.fov / 2));
    const wide = ((box.max.x - box.min.x) * 1.15) / 2 / this.camera.aspect;
    const dist = Math.max(span / 2, wide) / half;
    this.camera.position.set(0, focusY + 0.02, box.max.z + dist);
    this.camera.lookAt(0, focusY, 0);
  }

  private setMorph(name: string, v: number) {
    for (const m of this.morphMeshes) {
      const i = m.morphTargetDictionary![name];
      if (i !== undefined) m.morphTargetInfluences![i] = v;
    }
  }

  private pose(name: BoneName, x: number, y: number, z: number) {
    const b = this.bones.get(name);
    if (!b) return;
    b.bone.quaternion.copy(b.rest).multiply(this.tmpQ.setFromEuler(this.tmpE.set(x, y, z)));
  }

  private frame = (now: number) => {
    this.raf = requestAnimationFrame(this.frame);
    const dt = Math.min(50, now - (this.last || now));
    this.last = now;
    const s = now / 1000;
    const speaking = this.mode === "speaking";

    this.lips?.update(dt);
    if (this.analyser && this.source) {
      this.analyser.getFloatTimeDomainData(this.level);
      let sum = 0;
      for (const x of this.level) sum += x * x;
      this.energy = lerp(this.energy, Math.min(1, Math.sqrt(sum / this.level.length) * 6), 0.25);
    } else {
      this.energy = lerp(this.energy, speaking ? 0.45 + 0.35 * Math.sin(s * 9) : 0, 0.2);
    }

    let open = 0;
    for (const k of VISEMES) {
      let t = 0;
      if (speaking) t = this.source ? (this.vis.get(k) ?? 0) : k === "viseme_aa" ? Math.max(0, Math.sin(s * 11)) * 0.6 : 0;
      const v = lerp(this.mouth.get(k) ?? 0, t, 0.5);
      this.mouth.set(k, v);
      this.setMorph(k, v * 0.9);
      if (k !== "viseme_sil" && k !== "viseme_PP") open += v;
    }

    const target = MOODS[this.mode];
    for (const k of Object.keys(target) as (keyof Mood)[]) this.mood[k] = lerp(this.mood[k], target[k], 0.06);
    const laughTarget = now < this.laughUntil ? 1 : 0;
    this.laugh += Math.sign(laughTarget - this.laugh) * Math.min(Math.abs(laughTarget - this.laugh), dt / 140);
    this.setMorph("mouthSmile", Math.max(this.mood.mouthSmile, this.laugh) * (1 - 0.6 * Math.min(1, open)));
    this.setMorph("browInnerUp", Math.min(1, this.mood.browInnerUp + 0.25 * this.energy + 0.4 * this.laugh));
    this.setMorph("browDown", this.mood.browDown);
    this.setMorph("eyeSquintHappy", this.laugh);
    this.setMorph("tongueOut", this.mode === "idle" ? this.laugh * 0.8 : 0);

    this.nextBlink -= dt;
    if (this.nextBlink <= 0) {
      this.blink = 1;
      this.nextBlink = 1800 + Math.random() * 4200;
      if (Math.random() < 0.2) setTimeout(() => (this.blink = 1), 260);
    }
    this.blink = Math.max(0, this.blink - dt / 150);
    const lid = Math.sin(this.blink * Math.PI) * (1 - this.laugh);
    this.setMorph("eyeBlinkLeft", lid);
    this.setMorph("eyeBlinkRight", lid);

    this.nextLook -= dt;
    if (this.nextLook <= 0) {
      const roam = this.mode === "idle" ? 1 : 0.35;
      this.lookTarget =
        this.mode === "thinking"
          ? { x: 0.25, y: -0.2 }
          : { x: (Math.random() - 0.5) * 0.4 * roam, y: (Math.random() - 0.5) * 0.18 * roam };
      this.nextLook = this.mode === "idle" ? 900 + Math.random() * 2600 : 1600 + Math.random() * 2000;
    }
    this.look.x = lerp(this.look.x, this.lookTarget.x, 0.3);
    this.look.y = lerp(this.look.y, this.lookTarget.y, 0.3);
    this.pose("LeftEye", this.look.y, this.look.x, 0);
    this.pose("RightEye", this.look.y, this.look.x, 0);

    let tilt = Math.sin(s * 0.5) * 2 + Math.sin(s * 1.3) * 0.8;
    let nod = Math.sin(s * 1.6) * 1.2;
    let turn = Math.sin(s * 0.37) * 3;
    if (speaking) {
      tilt += Math.sin(s * 3.1) * 3 * this.energy;
      nod += 6 * this.energy;
    }
    if (this.mode === "listening") {
      tilt += 7;
      nod += Math.max(0, Math.sin(s * 2.2)) * 6;
    }
    if (this.mode === "thinking") {
      tilt -= 8;
      turn += 6;
    }
    this.pose("Neck", deg(nod * 0.4), deg(turn * 0.4), deg(tilt * 0.4));
    this.pose("Head", deg(nod * 0.6), deg(turn * 0.6), deg(tilt * 0.6));
    this.pose("Chest", deg(Math.sin(s * 1.6) * 1.2), 0, deg(Math.sin(s * 0.5) * 0.8));

    let up = 0;
    let sway = 0;
    if (this.waveAt) {
      const w = (now - this.waveAt) / 1000;
      up = Math.min(1, w / 0.4) * (w > 2 ? Math.max(0, 1 - (w - 2) / 0.45) : 1);
      sway = Math.sin(w * 11) * up;
      if (w > 2.5) this.waveAt = 0;
    }
    const { arm, fore, sway: sw } = this.rig.wave;
    const eu = easeOut(up);
    this.pose("RightArm", arm[0] * eu, arm[1] * eu, arm[2] * eu);
    this.pose("RightForeArm", fore[0] * eu + sw[0] * sway, fore[1] * eu + sw[1] * sway, fore[2] * eu + sw[2] * sway);

    if (this.rig.tail) {
      const speed = this.mode === "thinking" ? 3 : speaking || this.laugh > 0.5 ? 13 : 7;
      const amp = deg(this.mode === "thinking" ? 6 : 18);
      const [ax, ay, az] = this.rig.tail;
      (["Tail1", "Tail2", "Tail3"] as const).forEach((n, i) => {
        const w = Math.sin(s * speed - i * 0.6) * amp * (1 + i * 0.3);
        this.pose(n, ax * w, ay * w, az * w);
      });
    }

    this.renderer.render(this.scene, this.camera);
  };
}
