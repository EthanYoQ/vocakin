import { AudioLines, Play, Square } from "lucide-react";
import { useEffect, useState, useSyncExternalStore } from "react";
import { api, errorText, type Provider, type VoicesView } from "../api";

// 全页只有一个试听播放器：点新的就停掉正在放的
const sample = typeof Audio === "undefined" ? null : new Audio();

function subscribe(onChange: () => void) {
  const events = ["play", "pause", "ended"] as const;
  events.forEach((e) => sample?.addEventListener(e, onChange));
  return () => events.forEach((e) => sample?.removeEventListener(e, onChange));
}

const playingSrc = () => (sample && !sample.paused ? sample.src : null);

const sampleUrl = (voice: string) => `/voices/openai/${voice}.mp3`;

function toggleSample(voice: string) {
  if (!sample) return;
  const url = new URL(sampleUrl(voice), location.href).href;
  if (playingSrc() === url) {
    sample.pause();
    return;
  }
  sample.src = url;
  void sample.play();
}

/** 家长给这个孩子的每个伙伴挑音色。只有 OpenAI 线路有试听样本 */
export function CompanionVoices({ childId, nickname, provider }: { childId: number; nickname: string; provider: Provider }) {
  const [view, setView] = useState<VoicesView | null>(null);
  const [saving, setSaving] = useState<string | null>(null);
  const [status, setStatus] = useState<{ ok: boolean; text: string } | null>(null);
  const playing = useSyncExternalStore(subscribe, playingSrc, () => null);

  useEffect(() => {
    api<VoicesView>(`/api/children/${childId}/voices`).then(setView, (e) => setStatus({ ok: false, text: errorText(e) }));
  }, [childId, provider]);

  const choose = async (personaId: string, name: string, voice: string) => {
    setSaving(personaId);
    setStatus(null);
    try {
      setView(await api<VoicesView>(`/api/children/${childId}/voices/${personaId}`, { method: "PUT", body: { voice } }));
      setStatus({ ok: true, text: `${name} 的声音已保存，下次通话起生效` });
    } catch (e) {
      setStatus({ ok: false, text: errorText(e) });
    } finally {
      setSaving(null);
    }
  };

  if (!view) return status ? <p className="error">{status.text}</p> : null;
  const canPreview = view.provider === "openai";

  return (
    <section className="voices settings-section">
      <div className="settings-intro">
        <h3>
          <AudioLines size={18} /> 伙伴声音
        </h3>
        <p className="muted">
          只对 {nickname} 生效，下次通话起用新声音。{canPreview ? "" : "这条线路暂时没有试听。"}
        </p>
      </div>
      <div className="settings-body">
        <ul className="voice-rows">
        {view.companions.map((c) => {
          const url = new URL(sampleUrl(c.voice), location.href).href;
          const isPlaying = playing === url;
          return (
            <li key={c.persona_id} className="voice-row">
              <img className="voice-avatar" src={`/avatars/${c.persona_id}.webp`} alt="" />
              <strong className="voice-name">{c.name}</strong>
              <select
                aria-label={`${c.name} 的声音`}
                value={c.voice}
                disabled={saving === c.persona_id}
                onChange={(e) => void choose(c.persona_id, c.name, e.target.value)}
              >
                {view.options.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.label}
                    {o.id === c.default_voice ? "（默认）" : ""}
                    {canPreview ? ` · ${o.id}` : ""}
                  </option>
                ))}
              </select>
              {canPreview ? (
                <button
                  className="voice-play"
                  aria-label={isPlaying ? `停止试听 ${c.voice}` : `试听 ${c.voice}`}
                  onClick={() => toggleSample(c.voice)}
                >
                  {isPlaying ? <Square size={16} /> : <Play size={16} />}
                  {isPlaying ? "停止" : "试听"}
                </button>
              ) : (
                <span className="voice-play-slot" />
              )}
            </li>
          );
        })}
        </ul>
        {status && <p className={status.ok ? "ok" : "error"}>{status.text}</p>}
      </div>
    </section>
  );
}
