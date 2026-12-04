import { AVATAR_LABELS, type AvatarKind } from "./avatar";

// 每个角色一张立绘（web/public/avatars/<id>.webp），状态用 CSS 效果表现。
export function PersonaPortrait({ personaId, label, state }: { personaId: string; label: string; state: AvatarKind }) {
  return (
    <figure className={`portrait portrait-${state}`} data-state={state}>
      <img src={`/avatars/${personaId}.webp`} alt={label} />
      <figcaption className="portrait-state">{AVATAR_LABELS[state]}</figcaption>
    </figure>
  );
}
