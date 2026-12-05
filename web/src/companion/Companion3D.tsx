import { useEffect, useRef, useState } from "react";
import type { AvatarKind } from "../avatar";
import { PersonaPortrait } from "../Portrait";
import { CompanionSprite } from "./CompanionSprite";
import { companionFor, spriteFor } from "./registry";
import type { CompanionStage } from "./stage";

interface Props {
  personaId: string;
  label: string;
  state: AvatarKind;
  /** 伙伴语音的音轨，用来识别口型 */
  voice: MediaStreamTrack | null;
  /** 每次变化就挥一次手（例如会话开始时打招呼） */
  waveKey?: number;
}

// three.js 较大，只在聊天页按需加载
const loadStage = () => import("./stage").then((m) => m.CompanionStage);

export function Companion3D({ personaId, label, state, voice, waveKey }: Props) {
  const rig = companionFor(personaId);
  const sprite = spriteFor(personaId);
  const host = useRef<HTMLDivElement>(null);
  const [stage, setStage] = useState<CompanionStage | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!rig || !host.current) return;
    let alive = true;
    let created: CompanionStage | null = null;
    setFailed(false);
    loadStage()
      .then((Stage) => Stage.create(host.current!, rig))
      .then((s) => {
        if (alive) setStage((created = s));
        else s.dispose();
      })
      .catch(() => alive && setFailed(true));
    return () => {
      alive = false;
      created?.dispose();
      setStage(null);
    };
  }, [rig]);

  useEffect(() => stage?.setMode(state), [stage, state]);
  useEffect(() => stage?.setVoice(voice), [stage, voice]);
  useEffect(() => {
    if (waveKey) stage?.wave();
  }, [stage, waveKey]);

  if (sprite) return <CompanionSprite rig={sprite} label={label} state={state} voice={voice} waveKey={waveKey} />;
  // 没有 3D 模型的角色，或者设备不支持 WebGL，就退回立绘
  if (!rig || failed) return <PersonaPortrait personaId={personaId} label={label} state={state} />;
  return (
    <figure className={`companion3d ${stage ? "ready" : "loading"}`} data-state={state} aria-label={label}>
      <div ref={host} className="companion3d-canvas" />
      <figcaption className="companion3d-credit">{rig.credit}</figcaption>
    </figure>
  );
}
