import { useEffect, useState } from "react";
import { api, type PersonaView } from "../api";

interface Props {
  current: string;
  currentName: string;
  /** 换成别的伙伴；返回的 Promise 结束前按钮不可再点 */
  onSwitch: (personaId: string) => Promise<void>;
  /** 点当前伙伴：去选择页看介绍、改名字 */
  onEdit: () => void;
}

export function CompanionSwitcher({ current, currentName, onSwitch, onEdit }: Props) {
  const [personas, setPersonas] = useState<PersonaView[]>([]);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<PersonaView[]>("/api/personas").then(setPersonas, () => setPersonas([]));
  }, []);

  const pick = async (id: string) => {
    if (id === current) return onEdit();
    setBusy(true);
    try {
      await onSwitch(id);
    } finally {
      setBusy(false);
    }
  };

  return (
    <nav className="companion-switch" aria-label="换伙伴">
      {personas.map((p) => {
        const on = p.id === current;
        return (
          <button
            key={p.id}
            className={on ? "on" : ""}
            disabled={busy}
            onClick={() => void pick(p.id)}
            aria-label={on ? `${currentName}：看介绍、改名字` : `换成 ${p.default_name}`}
            aria-pressed={on}
            title={on ? "看介绍、改名字" : `换成 ${p.default_name}`}
          >
            <img src={`/avatars/${p.id}.webp`} alt="" />
            {on && <span>{currentName}</span>}
          </button>
        );
      })}
    </nav>
  );
}
