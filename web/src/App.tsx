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
  if (me.role === "child") return <ChildHome child={me.child} onChanged={refresh} onLogout={logout} />;
  return (
    <div className="shell">
      <TopBar who={`家长 ${me.username}`} onLogout={logout} />
      <ParentPage />
    </div>
  );
}

function TopBar({ who, onLogout }: { who: string; onLogout: () => void }) {
  return (
    <header className="topbar">
      <span className="brand">VocaKin</span>
      <span className="who">{who}</span>
      <button className="ghost" onClick={onLogout}>
        <LogOut size={18} /> 退出
      </button>
    </header>
  );
}

// 孩子首页自带品牌字和「我的」入口（退出登录收在里面），所以不套顶栏；选伙伴页没有这些入口，仍带顶栏
function ChildHome({ child, onChanged, onLogout }: { child: ChildView; onChanged: () => void; onLogout: () => void }) {
  const [picking, setPicking] = useState(!child.persona_id);
  if (picking || !child.persona_id) {
    return (
      <div className="shell">
        <TopBar who={child.nickname} onLogout={onLogout} />
        <PersonaPicker
          current={child}
          onPicked={() => {
            setPicking(false);
            onChanged();
          }}
        />
      </div>
    );
  }
  return (
    <ChatPage child={child} onChangePersona={() => setPicking(true)} onSwitched={onChanged} onLogout={onLogout} />
  );
}
