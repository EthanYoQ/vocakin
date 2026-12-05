// 3D 伙伴注册表：每个角色的模型文件、骨骼轴向差异和署名。
// 模型由 Codex+Blender 转换（见 docs/decisions.md），统一有 15 个 viseme_* 口型和同一套 Mixamo 风格骨骼名。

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
  bengbeng: {
    model: "/companions/bengbeng.glb",
    wave: { arm: [-1.45, 0, 0.45], fore: [-1.0, 0, 0], sway: [0, 0, 0.3] },
    frameBottom: "Chest",
    tail: [0, 0, 1],
    credit: '基于 "Blue Husky" by Smafams（CC-BY-4.0）',
  },
} as const satisfies Record<string, CompanionRig>;

export type CompanionId = keyof typeof COMPANIONS;

export function companionFor(personaId: string): CompanionRig | null {
  return (COMPANIONS as Record<string, CompanionRig>)[personaId] ?? null;
}

// 首页舞台的平涂底色（field）和切换按钮的浅色底（chip）。没登记的角色用 BengBeng 的配色
const COLORS: Record<string, { field: string; chip: string }> = {
  bengbeng: { field: "#9fd3f0", chip: "#cde9f8" },
  sprite: { field: "#b8e3b0", chip: "#c9ecc4" },
  elder: { field: "#ffc4b8", chip: "#ffd6cf" },
};

export const companionColors = (personaId: string) => COLORS[personaId] ?? COLORS.bengbeng;
