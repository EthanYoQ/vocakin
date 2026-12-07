import {
  ArrowLeftRight,
  AudioLines,
  KeyRound,
  LockKeyhole,
  PlugZap,
  Save,
  SlidersHorizontal,
  TrendingUp,
  UserPlus,
} from "lucide-react";
import { type FormEvent, type ReactNode, useCallback, useEffect, useState } from "react";
import {
  api,
  type ChildView,
  errorText,
  type KeyProvider,
  LEVELS,
  type Level,
  type Provider,
  type RealtimeTier,
  type TurnMode,
} from "../api";
import { CompanionVoices } from "./CompanionVoices";
import { ChildReport } from "./ParentReport";

// Gemini 孩子没有会后记忆，分析也没实测；豆包实时还有孩子第一句偶尔听不全的问题（见 docs/decisions.md）
const PROVIDER_LABELS: Record<Provider, string> = {
  openai: "OpenAI",
  gemini: "Gemini（实验中）",
  seed: "豆包实时（试验中）",
  doubao: "豆包三段式（原型）",
};
const KEY_PROVIDERS: KeyProvider[] = ["openai", "gemini"];
const TIER_LABELS: Record<RealtimeTier, string> = {
  standard: "标准 · gpt-realtime-2.1",
  mini: "省钱 · gpt-realtime-2.1-mini",
};
const TIER_SHORT: Record<RealtimeTier, string> = {
  standard: "标准档",
  mini: "省钱档",
};
const TURN_MODE_LABELS: Record<TurnMode, string> = {
  natural: "自然对话",
  push_to_talk: "按住说话",
};
const LEVEL_SOURCE_HINT = {
  default: "还没定级，第一次聊天时自动定级",
  placement: "伙伴定的级",
  parent: "家长设的",
};

type Status = { ok: boolean; text: string } | null;
type Tab = "report" | "settings" | "voice";
const TABS: { id: Tab; label: string; icon: ReactNode }[] = [
  { id: "report", label: "学习报告", icon: <TrendingUp size={16} /> },
  {
    id: "settings",
    label: "账户与规则",
    icon: <SlidersHorizontal size={16} />,
  },
  { id: "voice", label: "语音与声音", icon: <AudioLines size={16} /> },
];

const lineName = (provider: Provider, tier: RealtimeTier) =>
  provider === "openai" ? `OpenAI ${TIER_SHORT[tier]}` : PROVIDER_LABELS[provider];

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
    <main className="page parent-page">
      <header className="parent-head">
        <h1>家长控制台</h1>
        <p className="muted">每个孩子一张卡：看学习报告，调练习规则，切语音线路。</p>
      </header>
      {error && <p className="error">{error}</p>}
      {children.map((c) => (
        <ChildCard key={c.id} child={c} onSaved={replace} />
      ))}
      <h2 className="parent-subhead">账户管理</h2>
      <NewChildForm onCreated={(c) => setChildren((cs) => [...cs, c])} />
      <ChangeMyPassword />
    </main>
  );
}

/** 设置分区：左边标题和说明，右边表单 */
function Section({ title, desc, children }: { title: string; desc?: ReactNode; children: ReactNode }) {
  return (
    <section className="settings-section">
      <div className="settings-intro">
        <h3>{title}</h3>
        {desc && <p className="muted">{desc}</p>}
      </div>
      <div className="settings-body">{children}</div>
    </section>
  );
}

/** 一个表单项：标签一行，控件，下方灰字提示。标签不放长说明，同一行的控件才能对齐 */
function Field({
  label,
  hint,
  wide,
  children,
}: {
  label: string;
  hint?: ReactNode;
  wide?: boolean;
  children: ReactNode;
}) {
  return (
    <label className={wide ? "field wide" : "field"}>
      <span className="field-label">{label}</span>
      {children}
      {hint && <small className="field-hint">{hint}</small>}
    </label>
  );
}

function Actions({ status, children }: { status: Status; children: ReactNode }) {
  return (
    <div className="form-actions">
      {status && <p className={status.ok ? "ok" : "error"}>{status.text}</p>}
      <span className="spacer" />
      {children}
    </div>
  );
}

function useAction() {
  const [status, setStatus] = useState<Status>(null);
  const run = async (action: () => Promise<string | Status>) => {
    setStatus(null);
    try {
      const result = await action();
      setStatus(typeof result === "string" ? { ok: true, text: result } : result);
    } catch (e) {
      setStatus({ ok: false, text: errorText(e) });
    }
  };
  return [status, run] as const;
}

function NewChildForm({ onCreated }: { onCreated: (c: ChildView) => void }) {
  const empty = {
    nickname: "",
    grade: "",
    username: "",
    password: "",
    level: "" as Level | "",
  };
  const [form, setForm] = useState(empty);
  const [status, run] = useAction();

  const submit = (e: FormEvent) => {
    e.preventDefault();
    void run(async () => {
      onCreated(
        await api<ChildView>("/api/children", {
          body: { ...form, level: form.level || null },
        }),
      );
      setForm(empty);
      return "孩子账户已创建";
    });
  };

  const field = (key: keyof typeof empty) => ({
    value: form[key],
    onChange: (e: { target: { value: string } }) => setForm({ ...form, [key]: e.target.value }),
  });

  return (
    <form className="card" onSubmit={submit}>
      <Section title="新建孩子账户" desc="孩子用这里的用户名和密码登录。发给模型的只有昵称。">
        <div className="form-grid">
          <Field label="昵称">
            <input {...field("nickname")} />
          </Field>
          <Field label="年级">
            <input {...field("grade")} placeholder="例如 4" />
          </Field>
          <Field label="登录用户名">
            <input {...field("username")} />
          </Field>
          <Field label="登录密码" hint="至少 4 位，可以用 4 位数字">
            <input type="password" {...field("password")} />
          </Field>
          <Field label="英语等级" hint="不确定就留给第一次聊天自动定级">
            <select {...field("level")}>
              <option value="">自动定级</option>
              {LEVELS.map((l) => (
                <option key={l}>{l}</option>
              ))}
            </select>
          </Field>
        </div>
        <Actions status={status}>
          <button className="primary" type="submit">
            <UserPlus size={18} /> 创建
          </button>
        </Actions>
      </Section>
    </form>
  );
}

function ChildCard({ child, onSaved }: { child: ChildView; onSaved: (c: ChildView) => void }) {
  const [tab, setTab] = useState<Tab>("report");
  return (
    <article className="card child-card">
      <header className="child-head">
        <div>
          <h2>{child.nickname}</h2>
          <p className="muted">
            {child.username} · {child.grade} 年级 · {child.level} · 每天 {child.daily_minutes_limit} 分钟
          </p>
        </div>
        <span className="line-chip">{lineName(child.provider, child.realtime_tier)}</span>
      </header>
      <nav className="child-tabs" role="tablist">
        {TABS.map((t) => (
          <button
            key={t.id}
            role="tab"
            aria-selected={tab === t.id}
            className={tab === t.id ? "active" : ""}
            onClick={() => setTab(t.id)}
          >
            {t.icon} {t.label}
          </button>
        ))}
      </nav>
      <div className="child-tab-body">
        {tab === "report" && <ChildReport childId={child.id} />}
        {tab === "settings" && <ChildSettings child={child} onSaved={onSaved} />}
        {tab === "voice" && (
          <>
            <VoiceLine child={child} onSaved={onSaved} />
            <ApiKey child={child} onSaved={onSaved} />
            <CompanionVoices childId={child.id} nickname={child.nickname} provider={child.provider} />
          </>
        )}
      </div>
    </article>
  );
}

function ChildSettings({ child, onSaved }: { child: ChildView; onSaved: (c: ChildView) => void }) {
  const [profile, setProfile] = useState({
    nickname: child.nickname,
    grade: child.grade,
    username: child.username,
  });
  const [callName, setCallName] = useState(child.call_name ?? "");
  const [password, setPassword] = useState("");
  const [minutes, setMinutes] = useState(child.daily_minutes_limit);
  const [turnMode, setTurnMode] = useState<TurnMode>(child.turn_mode);
  const [quiet, setQuiet] = useState({
    on: child.quiet_on,
    start: child.quiet_start,
    end: child.quiet_end,
  });
  const [level, setLevel] = useState<Level>(child.level);
  const [status, run] = useAction();

  const save = () =>
    run(async () => {
      // 等级没改就不提交，免得把"自动定级"变成"家长设定"
      const body = {
        ...profile,
        daily_minutes_limit: minutes,
        turn_mode: turnMode,
        password: password || undefined,
        quiet_on: quiet.on,
        quiet_start: quiet.start,
        quiet_end: quiet.end,
        level: level === child.level ? undefined : level,
        call_name: callName.trim() === (child.call_name ?? "") ? undefined : callName.trim(),
      };
      onSaved(
        await api<ChildView>(`/api/children/${child.id}`, {
          method: "PATCH",
          body,
        }),
      );
      setPassword("");
      return password ? "设置和新密码已保存" : "设置已保存";
    });

  return (
    <>
      <Section title="基本信息" desc="昵称会发给模型，其余只在本站使用。和练习规则一起，点下方「保存设置」保存。">
        <div className="form-grid">
          {(["nickname", "grade", "username"] as const).map((key) => (
            <Field key={key} label={{ nickname: "昵称", grade: "年级", username: "登录用户名" }[key]}>
              <input value={profile[key]} onChange={(e) => setProfile({ ...profile, [key]: e.target.value })} />
            </Field>
          ))}
          <Field label="伙伴怎么称呼孩子" hint="留空时伙伴开场会问孩子">
            <input value={callName} onChange={(e) => setCallName(e.target.value)} maxLength={32} />
          </Field>
          <Field label="新密码" hint="不改就留空，至少 4 位">
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="new-password"
            />
          </Field>
        </div>
      </Section>
      <Section title="练习规则" desc="时长和深夜时段按北京时间算。">
        <div className="form-grid">
          <Field label="每日时长上限（分钟）" hint="1 到 240">
            <input
              type="number"
              min={1}
              max={240}
              value={minutes}
              onChange={(e) => setMinutes(Number(e.target.value))}
            />
          </Field>
          <Field label="对话模式" hint={turnMode === "natural" ? "孩子说完自动接话" : "按住按钮说话，松开伙伴再回"}>
            <select value={turnMode} onChange={(e) => setTurnMode(e.target.value as TurnMode)}>
              {Object.entries(TURN_MODE_LABELS).map(([v, label]) => (
                <option key={v} value={v}>
                  {label}
                </option>
              ))}
            </select>
          </Field>
          <Field label="英语等级" hint={LEVEL_SOURCE_HINT[child.level_source]}>
            <select value={level} onChange={(e) => setLevel(e.target.value as Level)}>
              {LEVELS.map((l) => (
                <option key={l}>{l}</option>
              ))}
            </select>
          </Field>
          <div className="field wide quiet">
            <label className="check">
              <input
                type="checkbox"
                checked={quiet.on}
                onChange={(e) => setQuiet({ ...quiet, on: e.target.checked })}
              />
              <span className="field-label">深夜时段不能开始聊天</span>
            </label>
            <div className="time-range">
              <input
                type="time"
                aria-label="深夜时段开始"
                required
                disabled={!quiet.on}
                value={quiet.start}
                onChange={(e) => setQuiet({ ...quiet, start: e.target.value })}
              />
              <span className="muted">到</span>
              <input
                type="time"
                aria-label="深夜时段结束"
                required
                disabled={!quiet.on}
                value={quiet.end}
                onChange={(e) => setQuiet({ ...quiet, end: e.target.value })}
              />
            </div>
            <small className="field-hint">聊到开始时间，伙伴会自然收尾</small>
          </div>
        </div>
        <Actions status={status}>
          <button className="primary" onClick={save}>
            <Save size={18} /> 保存设置
          </button>
        </Actions>
      </Section>
    </>
  );
}

function VoiceLine({ child, onSaved }: { child: ChildView; onSaved: (c: ChildView) => void }) {
  const [line, setLine] = useState<Provider>(child.provider);
  const [tier, setTier] = useState<RealtimeTier>(child.realtime_tier);
  const [status, run] = useAction();
  const unchanged = line === child.provider && (line !== "openai" || tier === child.realtime_tier);

  useEffect(() => setLine(child.provider), [child.provider]);

  const save = () =>
    run(async () => {
      const body = {
        provider: line,
        realtime_tier: line === "openai" ? tier : undefined,
      };
      onSaved(
        await api<ChildView>(`/api/children/${child.id}`, {
          method: "PATCH",
          body,
        }),
      );
      return `已切到${lineName(line, tier)}，下次开聊生效`;
    });

  return (
    <Section
      title="语音线路"
      desc={
        <>
          当前：{lineName(child.provider, child.realtime_tier)}
          。按账户切换，下次开聊生效。
        </>
      }
    >
      <div className="form-grid">
        <Field label="线路">
          <select value={line} onChange={(e) => setLine(e.target.value as Provider)}>
            {child.available_providers.map((v) => (
              <option key={v} value={v}>
                {PROVIDER_LABELS[v]}
              </option>
            ))}
          </select>
        </Field>
        {line === "openai" && (
          <Field label="OpenAI 模型" hint="两档用同一个 key">
            <select value={tier} onChange={(e) => setTier(e.target.value as RealtimeTier)}>
              {Object.entries(TIER_LABELS).map(([v, label]) => (
                <option key={v} value={v}>
                  {label}
                </option>
              ))}
            </select>
          </Field>
        )}
        {line === "openai" && tier === "mini" && (
          <p className="note wide">
            省钱档费用约为标准档的三成。实测纠错会漏掉少数错误，偶尔连续几轮都在纠错；孩子说到危险或难过时不一定改用中文安慰。
          </p>
        )}
        {line === "seed" && (
          <p className="note wide">
            豆包实时用服务器的火山 key，费用约为 OpenAI 标准档的四成，只支持自然对话。孩子开场第一句偶尔听不全。
          </p>
        )}
      </div>
      <Actions status={status}>
        <button className="primary" onClick={save} disabled={unchanged}>
          <ArrowLeftRight size={18} /> 切换线路
        </button>
      </Actions>
    </Section>
  );
}

function ApiKey({ child, onSaved }: { child: ChildView; onSaved: (c: ChildView) => void }) {
  const [provider, setProvider] = useState<KeyProvider>(child.api_key_provider === "gemini" ? "gemini" : "openai");
  const [apiKey, setApiKey] = useState("");
  const [status, run] = useAction();
  const saved =
    child.api_key_last4 && child.api_key_provider
      ? `已存 ${PROVIDER_LABELS[child.api_key_provider]} 的 key，末 4 位 ${child.api_key_last4}`
      : "还没有保存 key";

  const save = () =>
    run(async () => {
      onSaved(
        await api<ChildView>(`/api/children/${child.id}/key`, {
          method: "PUT",
          body: { provider, api_key: apiKey },
        }),
      );
      setApiKey("");
      return `key 已加密保存，线路也切到了 ${PROVIDER_LABELS[provider]}，可以点测试`;
    });

  const test = () =>
    run(async () => {
      const r = await api<{ ok: boolean; message: string }>(`/api/children/${child.id}/key/test`, { method: "POST" });
      return { ok: r.ok, text: r.message };
    });

  return (
    <Section title="API key" desc={<>{saved}。OpenAI 和 Gemini 线路用这里的 key，豆包实时不用填。</>}>
      <div className="form-grid">
        <Field label="厂商">
          <select value={provider} onChange={(e) => setProvider(e.target.value as KeyProvider)}>
            {KEY_PROVIDERS.map((v) => (
              <option key={v} value={v}>
                {PROVIDER_LABELS[v]}
              </option>
            ))}
          </select>
        </Field>
        <Field label="新 key" hint="加密保存，页面上只显示末 4 位">
          <input type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} autoComplete="off" />
        </Field>
      </div>
      <Actions status={status}>
        <button onClick={test} disabled={!child.api_key_last4}>
          <PlugZap size={18} /> 测试 key
        </button>
        <button className="primary" onClick={save} disabled={apiKey.length < 8}>
          <KeyRound size={18} /> 保存 key
        </button>
      </Actions>
    </Section>
  );
}

function ChangeMyPassword() {
  const empty = { current: "", next: "", again: "" };
  const [form, setForm] = useState(empty);
  const [status, run] = useAction();

  const submit = (e: FormEvent) => {
    e.preventDefault();
    void run(async () => {
      if (form.next.length < 6) return { ok: false, text: "新密码至少 6 位" };
      if (form.next !== form.again) return { ok: false, text: "两次输入的新密码不一样" };
      await api("/api/me/password", {
        body: { current_password: form.current, new_password: form.next },
      });
      setForm(empty);
      return "密码已修改，下次登录请用新密码";
    });
  };

  const field = (key: keyof typeof empty, autoComplete: string) => ({
    type: "password",
    value: form[key],
    autoComplete,
    onChange: (e: { target: { value: string } }) => setForm({ ...form, [key]: e.target.value }),
  });

  return (
    <form className="card" onSubmit={submit}>
      <Section title="修改我的密码" desc="家长账户的登录密码。">
        <div className="form-grid">
          <Field label="当前密码">
            <input {...field("current", "current-password")} />
          </Field>
          <Field label="新密码" hint="至少 6 位">
            <input {...field("next", "new-password")} />
          </Field>
          <Field label="再输一次新密码">
            <input {...field("again", "new-password")} />
          </Field>
        </div>
        <Actions status={status}>
          <button type="submit" disabled={!form.current || !form.next || !form.again}>
            <LockKeyhole size={18} /> 修改密码
          </button>
        </Actions>
      </Section>
    </form>
  );
}
