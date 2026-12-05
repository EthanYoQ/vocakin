import { useEffect, useState } from "react";
import { api, type PersonaView } from "../api";
import { companionColors } from "./registry";

interface Props {
  current: string;
  /** 换成别的伙伴；返回的 Promise 结束前按钮不可再点 */
  onSwitch: (personaId: string) => Promise<void>;
}

/** 舞台左下角「换个伙伴聊」：只列其他伙伴，当前伙伴的名字已经是舞台上的大字。 */
export function CompanionSwitcher({ current, onSwitch }: Props) {
  const [personas, setPersonas] = useState<PersonaView[]>([]);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<PersonaView[]>("/api/personas").then(setPersonas, () => setPersonas([]));
  }, []);

  const pick = async (id: string) => {
    setBusy(true);
    try {
      await onSwitch(id);
    } finally {
      setBusy(false);
    }
  };

  const others = personas.filter((p) => p.id !== current);
  if (!others.length) return null;
  return (
    <nav className="companion-switch" aria-label="换个伙伴聊">
      <span>换个伙伴聊</span>
      <div className="companion-switch-row">
        {others.map((p) => (
          <button
            key={p.id}
            disabled={busy}
            onClick={() => void pick(p.id)}
            aria-label={`换成 ${p.default_name}`}
            title={`换成 ${p.default_name}`}
            style={{ background: companionColors(p.id).chip }}
          >
            <img src={`/avatars/${p.id}-cut.webp`} alt="" />
          </button>
        ))}
      </div>
    </nav>
  );
}
