import { ArrowLeftRight, KeyRound, LockKeyhole, PlugZap, Save, UserPlus } from "lucide-react";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import {
  api, type ChildView, errorText, type KeyProvider, LEVELS, type Level, type Provider, type RealtimeTier, type TurnMode,
} from "../api";
import { CompanionVoices } from "./CompanionVoices";
import { ChildReport } from "./ParentReport";

// Gemini 孩子没有会后记忆，分析也没实测；豆包实时还有孩子第一句偶尔听不全的问题（见 docs/decisions.md）
const PROVIDER_LABELS: Record<Provider, string> = {
  openai: "OpenAI",
  gemini: "Gemini（实验中）",
  seed: "豆包实时（试验中，用服务器的 key）",
  doubao: "豆包三段式（原型）",
};
const KEY_PROVIDERS: KeyProvider[] = ["openai", "gemini"];
const TIER_LABELS: Record<RealtimeTier, string> = {
  standard: "标准：gpt-realtime-2.1",
  mini: "省钱：gpt-realtime-2.1-mini，约省七成",
};
const TURN_MODE_LABELS: Record<TurnMode, string> = { natural: "自然对话", push_to_talk: "按住说话" };

export function ParentPage() {
  const [children, setChildren] = useState<ChildView[]>([]);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      setChildren(await api<ChildView[]>("/api/children"));
    } catch (e) {
      setError(errorText(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const replace = (updated: ChildView) => setChildren((cs) => cs.map((c) => (c.id === updated.id ? updated : c)));

  return (
    <main className="page stack">
      {error && <p className="error">{error}</p>}
      {children.map((c) => (
        <ChildCard key={c.id} child={c} onSaved={replace} />
      ))}
      <NewChildForm onCreated={(c) => setChildren((cs) => [...cs, c])} />
      <ChangeMyPassword />
    </main>
  );
}

function NewChildForm({ onCreated }: { onCreated: (c: ChildView) => void }) {
  const empty = { nickname: "", grade: "", username: "", password: "", level: "" as Level | "" };
  const [form, setForm] = useState(empty);
  const [error, setError] = useState("");

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError("");
    try {
      onCreated(await api<ChildView>("/api/children", { body: { ...form, level: form.level || null } }));
      setForm(empty);
    } catch (err) {
      setError(errorText(err));
    }
  };

  const field = (key: keyof typeof empty) => ({
    value: form[key],
    onChange: (e: { target: { value: string } }) => setForm({ ...form, [key]: e.target.value }),
  });

  return (
    <form className="card stack" onSubmit={submit}>
      <h2>新建孩子账户</h2>
      <div className="grid">
        <label>
          昵称（发给模型的只有昵称）
          <input {...field("nickname")} />
        </label>
        <label>
          年级
          <input {...field("grade")} placeholder="例如 4" />
        </label>
        <label>
          登录用户名
          <input {...field("username")} />
        </label>
        <label>
          登录密码（至少 4 位）
          <input type="password" {...field("password")} placeholder="可以用 4 位数字" />
        </label>
        <label>
          英语等级
          <select {...field("level")}>
            <option value="">不确定，第一次聊天时自动定级</option>
            {LEVELS.map((l) => (
              <option key={l}>{l}</option>
            ))}
          </select>
        </label>
      </div>
      {error && <p className="error">{error}</p>}
      <div className="row">
        <button className="primary" type="submit">
          <UserPlus size={18} /> 创建
        </button>
      </div>
    </form>
  );
}

function ChildCard({ child, onSaved }: { child: ChildView; onSaved: (c: ChildView) => void }) {
  const [profile, setProfile] = useState({ nickname: child.nickname, grade: child.grade, username: child.username });
  const [callName, setCallName] = useState(child.call_name ?? "");
  const [password, setPassword] = useState("");
  const [minutes, setMinutes] = useState(child.daily_minutes_limit);
  const [turnMode, setTurnMode] = useState<TurnMode>(child.turn_mode);
  const [quiet, setQuiet] = useState({ on: child.quiet_on, start: child.quiet_start, end: child.quiet_end });
  const [level, setLevel] = useState<Level>(child.level);
  const [line, setLine] = useState<Provider>(child.provider);
  const [tier, setTier] = useState<RealtimeTier>(child.realtime_tier);
  const [provider, setProvider] = useState<KeyProvider>(child.api_key_provider === "gemini" ? "gemini" : "openai");
  const [apiKey, setApiKey] = useState("");
  const [status, setStatus] = useState<{ ok: boolean; text: string } | null>(null);

  const run = async (action: () => Promise<void>) => {
    setStatus(null);
    try {
      await action();
    } catch (e) {
      setStatus({ ok: false, text: errorText(e) });
    }
  };

  const saveSettings = () =>
    run(async () => {
      // 等级没改就不提交，免得把"自动定级"变成"家长设定"
      const body = {
        ...profile, daily_minutes_limit: minutes, turn_mode: turnMode, password: password || undefined,
        quiet_on: quiet.on, quiet_start: quiet.start, quiet_end: quiet.end,
        level: level === child.level ? undefined : level,
        call_name: callName.trim() === (child.call_name ?? "") ? undefined : callName.trim(),
      };
      onSaved(await api<ChildView>(`/api/children/${child.id}`, { method: "PATCH", body }));
      setPassword("");
      setStatus({ ok: true, text: password ? "设置和新密码已保存" : "设置已保存" });
    });

  const saveLine = () =>
    run(async () => {
      const body = { provider: line, realtime_tier: line === "openai" ? tier : undefined };
      onSaved(await api<ChildView>(`/api/children/${child.id}`, { method: "PATCH", body }));
      const name = line === "openai" ? `OpenAI ${TIER_LABELS[tier].split("：")[0]}档` : PROVIDER_LABELS[line];
      setStatus({ ok: true, text: `已切到${name}，下次开聊生效` });
    });

  const saveKey = () =>
    run(async () => {
      const body = { provider, api_key: apiKey };
      const saved = await api<ChildView>(`/api/children/${child.id}/key`, { method: "PUT", body });
      onSaved(saved);
      setLine(saved.provider);
      setApiKey("");
      setStatus({ ok: true, text: `key 已加密保存，线路也切到了 ${PROVIDER_LABELS[provider]}，可以点测试` });
    });

  const testKey = () =>
    run(async () => {
      const r = await api<{ ok: boolean; message: string }>(`/api/children/${child.id}/key/test`, { method: "POST" });
      setStatus({ ok: r.ok, text: r.message });
    });

  return (
    <section className="card stack">
      <h2>
        {child.nickname} <span className="muted">（{child.username}，{child.grade} 年级）</span>
      </h2>
      <div className="grid">
        {(["nickname", "grade", "username"] as const).map((key) => (
          <label key={key}>
            {{ nickname: "昵称", grade: "年级", username: "登录用户名" }[key]}
            <input value={profile[key]} onChange={(e) => setProfile({ ...profile, [key]: e.target.value })} />
          </label>
        ))}
        <label>
          伙伴怎么称呼孩子
          <input
            value={callName}
            onChange={(e) => setCallName(e.target.value)}
            maxLength={32}
            placeholder="留空：伙伴开场时会问孩子"
          />
        </label>
        <label>
          新密码（不改就留空）
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="new-password"
            placeholder="至少 4 位"
          />
        </label>
        <label>
          每日时长上限（分钟）
          <input type="number" min={1} max={240} value={minutes} onChange={(e) => setMinutes(Number(e.target.value))} />
        </label>
        <fieldset className="quiet-hours">
          <legend>深夜时段（北京时间）</legend>
          <label className="check">
            <input type="checkbox" checked={quiet.on} onChange={(e) => setQuiet({ ...quiet, on: e.target.checked })} />
            这段时间不能开始聊天，聊到开始时间伙伴会自然收尾
          </label>
          <div className="row">
            <label>
              从
              <input
                type="time"
                required
                disabled={!quiet.on}
                value={quiet.start}
                onChange={(e) => setQuiet({ ...quiet, start: e.target.value })}
              />
            </label>
            <label>
              到
              <input
                type="time"
                required
                disabled={!quiet.on}
                value={quiet.end}
                onChange={(e) => setQuiet({ ...quiet, end: e.target.value })}
              />
            </label>
          </div>
        </fieldset>
        <label>
          对话模式
          <select value={turnMode} onChange={(e) => setTurnMode(e.target.value as TurnMode)}>
            {Object.entries(TURN_MODE_LABELS).map(([v, label]) => (
              <option key={v} value={v}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <label>
          英语等级{child.level_source === "default" ? "（第一次聊天时自动定级）" : child.level_source === "placement" ? "（伙伴定级）" : ""}
          <select value={level} onChange={(e) => setLevel(e.target.value as Level)}>
            {LEVELS.map((l) => (
              <option key={l}>{l}</option>
            ))}
          </select>
        </label>
      </div>
      <div className="row">
        <button onClick={saveSettings}>
          <Save size={18} /> 保存设置
        </button>
      </div>
      <div className="grid">
        <label>
          语音线路（当前：{PROVIDER_LABELS[child.provider]}
          {child.provider === "openai" ? `，${TIER_LABELS[child.realtime_tier].split("：")[0]}` : ""}）
          <select value={line} onChange={(e) => setLine(e.target.value as Provider)}>
            {child.available_providers.map((v) => (
              <option key={v} value={v}>
                {PROVIDER_LABELS[v]}
              </option>
            ))}
          </select>
        </label>
        {line === "openai" && (
          <label>
            OpenAI 模型（同一个 key）
            <select value={tier} onChange={(e) => setTier(e.target.value as RealtimeTier)}>
              {Object.entries(TIER_LABELS).map(([v, label]) => (
                <option key={v} value={v}>
                  {label}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      {line === "openai" && tier === "mini" && (
        <p className="muted">省钱档实测：纠错漏掉少数错误，偶尔连续几轮都纠错；孩子说到危险或难过时不一定改用中文安慰。适合控制费用的账户。</p>
      )}
      {line === "seed" && (
        <p className="muted">豆包实时约比 OpenAI 标准档省六成，只支持自然对话；孩子开场第一句偶尔听不全。</p>
      )}
      <div className="row">
        <button
          onClick={saveLine}
          disabled={line === child.provider && (line !== "openai" || tier === child.realtime_tier)}
        >
          <ArrowLeftRight size={18} /> 切换线路
        </button>
      </div>
      <div className="grid">
        <label>
          填 key 的厂商
          <select value={provider} onChange={(e) => setProvider(e.target.value as KeyProvider)}>
            {KEY_PROVIDERS.map((v) => (
              <option key={v} value={v}>
                {PROVIDER_LABELS[v]}
              </option>
            ))}
          </select>
        </label>
        <label>
          API key{" "}
          {child.api_key_last4 && child.api_key_provider
            ? `（已存 ${PROVIDER_LABELS[child.api_key_provider]}，末 4 位 ${child.api_key_last4}）`
            : "（未配置）"}
          <input type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} autoComplete="off" />
        </label>
      </div>
      <div className="row">
        <button onClick={saveKey} disabled={apiKey.length < 8}>
          <KeyRound size={18} /> 保存 key
        </button>
        <button onClick={testKey} disabled={!child.api_key_last4}>
          <PlugZap size={18} /> 测试 key
        </button>
      </div>
      {status && <p className={status.ok ? "ok" : "error"}>{status.text}</p>}
      <CompanionVoices childId={child.id} nickname={child.nickname} provider={child.provider} />
      <ChildReport childId={child.id} />
    </section>
  );
}

function ChangeMyPassword() {
  const empty = { current: "", next: "", again: "" };
  const [form, setForm] = useState(empty);
  const [status, setStatus] = useState<{ ok: boolean; text: string } | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setStatus(null);
    if (form.next.length < 6) return setStatus({ ok: false, text: "新密码至少 6 位" });
    if (form.next !== form.again) return setStatus({ ok: false, text: "两次输入的新密码不一样" });
    try {
      await api("/api/me/password", { body: { current_password: form.current, new_password: form.next } });
      setForm(empty);
      setStatus({ ok: true, text: "密码已修改，下次登录请用新密码" });
    } catch (err) {
      setStatus({ ok: false, text: errorText(err) });
    }
  };

  const field = (key: keyof typeof empty, autoComplete: string) => ({
    type: "password",
    value: form[key],
    autoComplete,
    onChange: (e: { target: { value: string } }) => setForm({ ...form, [key]: e.target.value }),
  });

  return (
    <form className="card stack" onSubmit={submit}>
      <h2>修改我的密码</h2>
      <div className="grid">
        <label>
          当前密码
          <input {...field("current", "current-password")} />
        </label>
        <label>
          新密码（至少 6 位）
          <input {...field("next", "new-password")} />
        </label>
        <label>
          再输一次新密码
          <input {...field("again", "new-password")} />
        </label>
      </div>
      {status && <p className={status.ok ? "ok" : "error"}>{status.text}</p>}
      <div className="row">
        <button type="submit" disabled={!form.current || !form.next || !form.again}>
          <LockKeyhole size={18} /> 修改密码
        </button>
      </div>
    </form>
  );
}
