// 伙伴注册表。3D 角色登记模型文件、骨骼轴向差异和署名；2D 角色登记帧图目录和局部帧的位置。
// 3D 模型由 Codex+Blender 转换（见 docs/decisions.md），统一有 15 个 viseme_* 口型和同一套 Mixamo 风格骨骼名。

type Euler3 = readonly [number, number, number];

export interface CompanionRig {
  model: string;
  /** 挥手时上臂、前臂的旋转（弧度，乘在绑定姿势上），sway 是前臂左右摆动的轴 */
  wave: { arm: Euler3; fore: Euler3; sway: Euler3 };
  /** 镜头下沿对准的骨骼：人形角色看到腰，狗看到胸口 */
  frameBottom: "Hips" | "Chest";
  /** 摇尾巴的旋转轴，没有尾巴的角色不填 */
  tail?: Euler3;
  credit: string;
}

const SPRITE_CREDIT = "Rig (CC-BY) Blender Foundation | studio.blender.org";

export const COMPANIONS = {
  sprite: {
    model: "/companions/sprite.glb",
    wave: { arm: [1.2, 0, -0.9], fore: [0.3, 0, -1.3], sway: [0, 0, 0.3] },
    frameBottom: "Hips",
    credit: SPRITE_CREDIT,
  },
  elder: {
    model: "/companions/elder.glb",
    wave: { arm: [1.9, 0, -0.45], fore: [0.1, 0, -1.4], sway: [0, 0, 0.3] },
    frameBottom: "Hips",
    credit: SPRITE_CREDIT,
  },
} as const satisfies Record<string, CompanionRig>;

type Box = readonly [x: number, y: number, w: number, h: number];

export interface SpriteRig {
  /** 帧图目录：base.webp 是抠好背景的整张底图，其余是嘴、眼的局部帧 */
  dir: string;
  /** 底图边长（像素），局部帧的位置按它换算 */
  size: number;
  /** mouth_mid / mouth_open / mouth_o 三张嘴型帧在底图上的位置 */
  mouth: Box;
  /** eyes_closed / eyes_happy 两张眼睛帧在底图上的位置 */
  eyes: Box;
}

// 帧图由 tools/companion2d 的脚本生成，见 docs/decisions.md
const SPRITES: Record<string, SpriteRig> = {
  bengbeng: { dir: "/companions/bengbeng/", size: 1024, mouth: [336, 646, 400, 378], eyes: [310, 440, 414, 176] },
  heidou: { dir: "/companions/heidou/", size: 1024, mouth: [330, 630, 310, 280], eyes: [252, 410, 446, 174] },
  huihui: { dir: "/companions/huihui/", size: 1024, mouth: [380, 600, 310, 250], eyes: [295, 370, 460, 217] },
  chunjuan: { dir: "/companions/chunjuan/", size: 1024, mouth: [410, 650, 270, 210], eyes: [300, 438, 460, 204] },
};

export function companionFor(personaId: string): CompanionRig | null {
  return (COMPANIONS as Record<string, CompanionRig>)[personaId] ?? null;
}

export const spriteFor = (personaId: string): SpriteRig | null => SPRITES[personaId] ?? null;

// 首页舞台的平涂底色（field）和切换按钮的浅色底（chip）。没登记的角色用 BengBeng 的配色
const COLORS: Record<string, { field: string; chip: string }> = {
  bengbeng: { field: "#9fd3f0", chip: "#cde9f8" },
  sprite: { field: "#b8e3b0", chip: "#c9ecc4" },
  elder: { field: "#ffc4b8", chip: "#ffd6cf" },
  heidou: { field: "#c9b8f5", chip: "#ddd2fa" },
  huihui: { field: "#f5d98c", chip: "#fae8bb" },
  chunjuan: { field: "#9fdcd3", chip: "#c9ece6" },
};

export const companionColors = (personaId: string) => COLORS[personaId] ?? COLORS.bengbeng;
