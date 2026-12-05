import { useEffect, useRef, useState } from "react";
import type { AvatarKind } from "../avatar";
import type { SpriteRig } from "./registry";
import { SpriteStage } from "./sprite";

interface Props {
  rig: SpriteRig;
  label: string;
  state: AvatarKind;
  voice: MediaStreamTrack | null;
  waveKey?: number;
}

/** 2D 伙伴：和 Companion3D 同样的接口和外框，舞台上只是换了一种画法 */
export function CompanionSprite({ rig, label, state, voice, waveKey }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const [stage, setStage] = useState<SpriteStage | null>(null);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    const s = new SpriteStage(host.current!, rig);
    setStage(s);
    setReady(false);
    let alive = true;
    // 某一帧解码失败也照样显示，最多是那个口型不出现
    s.ready().finally(() => alive && setReady(true));
    return () => {
      alive = false;
      s.dispose();
      setStage(null);
    };
  }, [rig]);

  useEffect(() => stage?.setMode(state), [stage, state]);
  useEffect(() => stage?.setVoice(voice), [stage, voice]);
  useEffect(() => {
    if (waveKey) stage?.wave();
  }, [stage, waveKey]);

  return (
    <figure className={`companion3d companion-sprite ${ready ? "ready" : "loading"}`} data-state={state} aria-label={label}>
      <div ref={host} className="companion3d-canvas" />
    </figure>
  );
}
