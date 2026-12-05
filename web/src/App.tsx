import { LogOut } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api, type ChildView, type Me } from "./api";
import { ChatPage } from "./pages/Chat";
import { LoginPage } from "./pages/Login";
import { ParentPage } from "./pages/Parent";
import { PersonaPicker } from "./pages/PersonaPicker";

type Screen = { kind: "loading" } | { kind: "login" } | { kind: "me"; me: Me };

export function App() {
  const [screen, setScreen] = useState<Screen>({ kind: "loading" });

  const refresh = useCallback(async () => {
    try {
      setScreen({ kind: "me", me: await api<Me>("/api/me") });
    } catch {
      setScreen({ kind: "login" });
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const logout = async () => {
    await api("/api/logout", { method: "POST" });
    setScreen({ kind: "login" });
  };

  if (screen.kind === "loading") return <main className="page center">加载中</main>;
  if (screen.kind === "login") return <LoginPage onLoggedIn={refresh} />;

  const me = screen.me;
  return (
    <div className="shell">
      <header className="topbar">
        <span className="brand">VocaKin</span>
        <span className="who">{me.role === "parent" ? `家长 ${me.username}` : me.child.nickname}</span>
        <button className="ghost" onClick={logout}>
          <LogOut size={18} /> 退出
        </button>
      </header>
      {me.role === "parent" ? <ParentPage /> : <ChildHome child={me.child} onChanged={refresh} />}
    </div>
  );
}

function ChildHome({ child, onChanged }: { child: ChildView; onChanged: () => void }) {
  const [picking, setPicking] = useState(!child.persona_id);
  if (picking || !child.persona_id) {
    return (
      <PersonaPicker
        current={child}
        onPicked={() => {
          setPicking(false);
          onChanged();
        }}
      />
    );
  }
  return <ChatPage child={child} onChangePersona={() => setPicking(true)} onSwitched={onChanged} />;
}
