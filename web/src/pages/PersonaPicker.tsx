import { Check } from "lucide-react";
import { useEffect, useState } from "react";
import { api, type ChildView, errorText, type PersonaView } from "../api";
import { PersonaPortrait } from "../Portrait";

export function PersonaPicker({ current, onPicked }: { current: ChildView; onPicked: () => void }) {
  const [personas, setPersonas] = useState<PersonaView[]>([]);
  const [selected, setSelected] = useState<string | null>(current.persona_id);
  const [name, setName] = useState(current.persona_name ?? "");
  const [error, setError] = useState("");

  useEffect(() => {
    api<PersonaView[]>("/api/personas").then(setPersonas, (e) => setError(errorText(e)));
  }, []);

  const choose = (p: PersonaView) => {
    setSelected(p.id);
    setName(p.default_name);
  };

  const confirm = async () => {
    try {
      await api("/api/me/persona", { body: { persona_id: selected, persona_name: name } });
      onPicked();
    } catch (e) {
      setError(errorText(e));
    }
  };

  return (
    <main className="page stack">
      <h2>选一个英语伙伴</h2>
      <p className="muted">它会记住你们聊过的事。以后也可以换。</p>
      <div className="grid persona-grid">
        {personas.map((p) => (
          <button key={p.id} className={`persona ${selected === p.id ? "selected" : ""}`} onClick={() => choose(p)}>
            <PersonaPortrait personaId={p.id} label={p.default_name} state="idle" />
            <strong>{p.default_name}</strong>
            <span className="muted">{p.intro_line}</span>
          </button>
        ))}
      </div>
      {selected && (
        <div className="card row">
          <label style={{ flex: 1 }}>
            给它起个名字（可以不改）
            <input value={name} onChange={(e) => setName(e.target.value)} maxLength={32} />
          </label>
          <button className="primary" onClick={confirm} disabled={!name.trim()}>
            <Check size={18} /> 就是它了
          </button>
        </div>
      )}
      {error && <p className="error">{error}</p>}
    </main>
  );
}
