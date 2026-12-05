import {
  ArrowLeft,
  BookHeart,
  BookOpen,
  Check,
  Flame,
  LoaderCircle,
  MessageCircleQuestion,
  Pencil,
  Play,
  Quote,
  Sparkles,
  Ticket,
} from "lucide-react";
import { useEffect, useState } from "react";
import { api, ApiError, type CheckinView, errorText, type KeptCardView, type SettlementView } from "../api";
import { calendarCells, type CellKind, madeUpYesterday, turnsToGo } from "../checkin";

const POLL_MS = 2000;
const POLL_LIMIT_MS = 60_000;

/** 聊天结束后的结算页：打卡一进来就有，趣事卡、高光句、明日悬念等伙伴整理完再出现。 */
export function SettlementPage(props: { companion: string; onContinue: () => void; onHome: () => void }) {
  const [view, setView] = useState<SettlementView | null>(null);
  const [error, setError] = useState("");
  const [gaveUp, setGaveUp] = useState(false);

  useEffect(() => {
    let stopped = false;
    const began = Date.now();
    const poll = async () => {
      try {
        const v = await api<SettlementView>("/api/me/settlement");
        if (stopped) return;
        setView(v);
        if (v.analysis !== "pending") return;
      } catch (e) {
        if (stopped) return;
        const closing = e instanceof ApiError && e.status === 409;
        if (!closing || Date.now() - began > POLL_LIMIT_MS) {
          setError(errorText(e));
          return;
        }
      }
      if (Date.now() - began > POLL_LIMIT_MS) setGaveUp(true);
      else setTimeout(poll, POLL_MS);
    };
    void poll();
    return () => {
      stopped = true;
    };
  }, []);

  if (error) return <main className="page settlement"><p className="error">{error}</p><HomeButton onHome={props.onHome} /></main>;
  if (!view) return <main className="page settlement center-text"><LoaderCircle className="spin" size={32} /></main>;

  return (
    <main className="page settlement stack">
      <CheckinHero checkin={view.checkin} />
      {view.analysis === "pending" && (
        <section className="card soft center-text">
          <LoaderCircle className="spin" size={28} />
          <p className="big-text">
            {gaveUp ? `${props.companion} 还在整理，下次聊天前一定整理好` : `${props.companion} 正在整理今天的趣事…`}
          </p>
        </section>
      )}
      {view.analysis === "too_short" && (
        <section className="card soft center-text">
          <p className="big-text">今天聊得有点短，下次多讲讲你的事吧</p>
        </section>
      )}
      {view.fun_card && <FunCardEditor sessionId={view.session_id} card={view.fun_card} />}
      {view.highlight && (
        <section className="card highlight">
          <h3>
            <Quote size={22} /> 你今天说得最棒的一句
          </h3>
          <p className="quote">{view.highlight}</p>
        </section>
      )}
      {view.hook && (
        <section className="card hook">
          <h3>
            <MessageCircleQuestion size={22} /> 下次 {props.companion} 想问你
          </h3>
          <p className="big-text">{view.hook}</p>
        </section>
      )}
      <div className="row centered">
        <button className="primary big" onClick={props.onContinue}>
          <Play size={20} /> 继续聊
        </button>
        <HomeButton onHome={props.onHome} />
      </div>
    </main>
  );
}

function HomeButton({ onHome }: { onHome: () => void }) {
  return (
    <button className="big" onClick={onHome}>
      <ArrowLeft size={20} /> 回到首页
    </button>
  );
}

function CheckinHero({ checkin }: { checkin: CheckinView }) {
  const togo = turnsToGo(checkin);
  return (
    <section className={`card checkin-hero ${checkin.today_done ? "lit" : ""}`}>
      <div className="flame">
        <Flame size={56} strokeWidth={2.2} />
      </div>
      <div className="stack tight">
        {checkin.today_done ? (
          <p className="hero-title">今天点亮啦！</p>
        ) : (
          <p className="hero-title">再聊 {togo} 轮就能点亮今天</p>
        )}
        <p className="hero-sub">
          已经连续 <strong className="streak-number">{checkin.streak}</strong> 天
        </p>
        {checkin.today_done && madeUpYesterday(checkin) && (
          <p className="makeup-note">
            <Ticket size={18} /> 补签卡帮你补上了昨天，连续没有断
          </p>
        )}
      </div>
      <WeekStrip checkin={checkin} />
    </section>
  );
}

const CELL_LABEL: Record<CellKind, string> = {
  practiced: "练过",
  made_up: "补签",
  missed: "没练",
  today: "今天",
  none: "",
};

export function WeekStrip({ checkin, days = 7 }: { checkin: CheckinView; days?: number }) {
  const cells = calendarCells(checkin, days);
  return (
    <div className="week-strip">
      {cells.map((c) => (
        <div key={c.day} className={`day-cell ${c.kind}`} title={`${c.day} ${CELL_LABEL[c.kind]}`}>
          <span className="dot">
            {c.kind === "practiced" && <Check size={16} strokeWidth={3} />}
            {c.kind === "made_up" && <Ticket size={14} />}
          </span>
          <span className="day-num">{Number(c.day.slice(8))}</span>
        </div>
      ))}
    </div>
  );
}

function FunCardEditor({ sessionId, card }: { sessionId: number; card: NonNullable<SettlementView["fun_card"]> }) {
  const [title, setTitle] = useState(card.title);
  const [editing, setEditing] = useState(false);
  const [kept, setKept] = useState(card.kept);
  const [error, setError] = useState("");

  const keep = async () => {
    setError("");
    try {
      await api(`/api/me/fun-cards/${sessionId}`, { method: "PUT", body: { title: title.trim() || null } });
      setKept(true);
      setEditing(false);
    } catch (e) {
      setError(errorText(e));
    }
  };

  return (
    <section className="card fun-card">
      <p className="fun-label">
        <Sparkles size={20} /> 今天的趣事卡
      </p>
      {editing ? (
        <input
          className="fun-title-input"
          value={title}
          maxLength={80}
          autoFocus
          onChange={(e) => setTitle(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && void keep()}
        />
      ) : (
        <h2 className="fun-title">{title}</h2>
      )}
      <p className="fun-summary">{card.summary}</p>
      <div className="row">
        <button className="ghost" onClick={() => setEditing((v) => !v)}>
          <Pencil size={18} /> {editing ? "不改了" : "改标题"}
        </button>
        {kept && !editing ? (
          <span className="kept">
            <BookHeart size={20} /> 已收进趣事集
          </span>
        ) : (
          <button className="primary" onClick={keep}>
            <BookHeart size={20} /> {kept ? "保存新标题" : "收进趣事集"}
          </button>
        )}
      </div>
      {error && <p className="error">{error}</p>}
    </section>
  );
}

/** 孩子首页的打卡条：连续天数、本月补签卡、趣事集入口。 */
export function HomeStats({ onOpenCards, onOpenLast }: { onOpenCards: () => void; onOpenLast: () => void }) {
  const [checkin, setCheckin] = useState<CheckinView | null>(null);
  useEffect(() => {
    api<CheckinView>("/api/me/checkin").then(setCheckin, () => setCheckin(null));
  }, []);
  if (!checkin) return null;
  return (
    <section className="home-stats">
      <div className={`stat ${checkin.today_done ? "lit" : ""}`}>
        <Flame size={28} />
        <div>
          <strong>{checkin.streak}</strong>
          <span>连续天数</span>
        </div>
      </div>
      <div className="stat">
        <Ticket size={28} />
        <div>
          <strong>{checkin.makeup_left_this_month}</strong>
          <span>本月补签卡</span>
        </div>
      </div>
      <button className="stat stat-button" onClick={onOpenCards}>
        <BookOpen size={28} />
        <div>
          <strong>趣事集</strong>
          <span>看看收藏的趣事</span>
        </div>
      </button>
      {checkin.total_days > 0 && (
        <button className="ghost wide-button" onClick={onOpenLast}>
          <Sparkles size={18} /> 看上次聊天的结算
        </button>
      )}
      {checkin.streak_at_risk && (
        <p className="makeup-note wide">
          <Ticket size={18} /> 昨天没聊，今天聊完会自动用补签卡，连续不会断
        </p>
      )}
    </section>
  );
}

/** 《趣事集》：孩子收藏的趣事卡。 */
export function FunCardsPage({ onBack }: { onBack: () => void }) {
  const [cards, setCards] = useState<KeptCardView[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    api<KeptCardView[]>("/api/me/fun-cards").then(setCards, (e) => setError(errorText(e)));
  }, []);
  return (
    <main className="page stack">
      <div className="row">
        <button className="big" onClick={onBack}>
          <ArrowLeft size={20} /> 回去聊天
        </button>
        <h2 className="page-title">
          <BookOpen size={26} /> 我的趣事集
        </h2>
      </div>
      {error && <p className="error">{error}</p>}
      {cards?.length === 0 && <p className="big-text muted">还没有收藏的趣事卡。聊完天在结算页点「收进趣事集」就会出现在这里。</p>}
      <div className="card-grid">
        {cards?.map((c) => (
          <article key={c.session_id} className="card fun-card small">
            <p className="fun-date">{c.day}</p>
            <h3 className="fun-title">{c.title}</h3>
            <p className="fun-summary">{c.summary}</p>
          </article>
        ))}
      </div>
    </main>
  );
}
