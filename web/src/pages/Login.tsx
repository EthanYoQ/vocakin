import { LogIn } from "lucide-react";
import { type FormEvent, useState } from "react";
import { api, errorText } from "../api";

export function LoginPage({ onLoggedIn }: { onLoggedIn: () => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError("");
    try {
      await api("/api/login", { body: { username, password } });
      onLoggedIn();
    } catch (err) {
      setError(errorText(err));
    }
  };

  return (
    <main className="page center">
      <form className="card login" onSubmit={submit}>
        <h1>VocaKin</h1>
        <p className="muted">家长和孩子都从这里登录</p>
        <label>
          用户名
          <input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" />
        </label>
        <label>
          密码
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
          />
        </label>
        {error && <p className="error">{error}</p>}
        <button className="primary" type="submit">
          <LogIn size={18} /> 登录
        </button>
      </form>
    </main>
  );
}
