import { AVATAR_LABELS, type AvatarKind } from "./avatar";

// 立绘还没画，先用按角色固定颜色的纯色卡片占位。换成图片时只改这个组件。
const PLACEHOLDER_COLORS: Record<string, string> = {
  pip: "#e7894a",
  momo: "#4a7fc1",
  bolt: "#8a8f99",
  luna: "#c46a9a",
  leo: "#3f9a6b",
  nova: "#6d5bc4",
};

export function PersonaPortrait({ personaId, label, state }: { personaId: string; label: string; state: AvatarKind }) {
  return (
    <div
      className={`portrait portrait-${state}`}
      style={{ background: PLACEHOLDER_COLORS[personaId] ?? "#7a8090" }}
      data-state={state}
    >
      <span className="portrait-name">{label}</span>
      <span className="portrait-state">{AVATAR_LABELS[state]}</span>
    </div>
  );
}
