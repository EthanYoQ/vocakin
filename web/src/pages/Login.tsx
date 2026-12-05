import { type FormEvent, useState } from "react";
import { api, errorText } from "../api";

// 登录页的四只宠物：BengBeng 站中间最前，黑豆和灰灰在两侧，春卷在后排
const FRIENDS = [
  { id: "heidou", name: "Heidou" },
  { id: "bengbeng", name: "BengBeng" },
  { id: "huihui", name: "Huihui" },
  { id: "chunjuan", name: "Chunjuan" },
] as const;

export function LoginPage({ onLoggedIn }: { onLoggedIn: () => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      await api("/api/login", { body: { username, password } });
      onLoggedIn();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="login-page">
      <section className="login-stage">
        <span className="login-brand">VocaKin</span>
        <h1 className="login-hello">
          Hello,
          <br />
          friend!
        </h1>
        <p className="login-sub">你的英文好朋友在等你</p>
        <div className="login-friends">
          {FRIENDS.map((f) => (
            <img key={f.id} className={`login-friend login-${f.id}`} src={`/login/${f.id}.webp`} alt={f.name} />
          ))}
        </div>
      </section>
      <form className="login-sheet" onSubmit={submit}>
        <h2 className="login-title">欢迎回来</h2>
        <label className="login-field">
          <span>账号</span>
          <input
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoComplete="username"
            autoCapitalize="none"
            spellCheck={false}
            placeholder="家长帮你起的账号名"
            required
          />
        </label>
        <label className="login-field">
          <span>密码</span>
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
            required
          />
        </label>
        {error && (
          <p className="login-error" role="alert">
            {error}
          </p>
        )}
        <button className="login-go" type="submit" disabled={busy}>
          {busy ? "正在进去…" : "进去找它们玩"}
        </button>
        <p className="login-help">家长也从这里登录。忘了密码，请爸爸妈妈帮忙。</p>
      </form>
    </main>
  );
}
