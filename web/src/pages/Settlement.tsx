import {
  ArrowLeft,
  BookHeart,
  BookOpen,
  Check,
  Flame,
  LoaderCircle,
  LogOut,
  MessageCircleQuestion,
  Pencil,
  Play,
  Quote,
  Sparkles,
  Star,
  Ticket,
} from "lucide-react";
import { type CSSProperties, useEffect, useState } from "react";
import {
  api,
  ApiError,
  type CheckinView,
  errorText,
  type FriendView,
  type KeptCardView,
  type MyStarsView,
  type SettlementView,
  type StarView,
} from "../api";
import { calendarCells, type CellKind, madeUpYesterday, turnsToGo } from "../checkin";
import { companionColors } from "../companion/registry";
import { LEVEL_TITLE, nextStoryText, segments, STAR_TITLE, starHint } from "../friendship";
import { SegmentBar } from "../Stars";

const POLL_MS = 2000;
const POLL_LIMIT_MS = 60_000;
// 星星一颗一颗揭晓的间隔，和 styles.css 里 .reveal-star 的 animation-delay 对应
const REVEAL_STEP_S = 0.5;

/** 聊天结束后的结算页：先揭晓今天的星星和好友进度，再是趣事卡、高光句、明日悬念和打卡。
 *  星星要等会后分析结清才定，分析没完成时星星区只显示在整理。 */
export function SettlementPage(props: {
  companion: string;
  childName: string;
  onContinue: () => void;
  onHome: () => void;
}) {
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

  if (error)
    return (
      <main className="reveal">
        <div className="reveal-body">
          <p className="error">{error}</p>
          <button className="reveal-home" onClick={props.onHome}>
            回到首页
          </button>
        </div>
      </main>
    );
  if (!view)
    return (
      <main className="reveal reveal-loading">
        <LoaderCircle className="spin" size={32} />
      </main>
    );

  const personaId = view.persona_id ?? "";
  const name = view.friendship?.name ?? props.companion;
  const pending = view.analysis === "pending";

  return (
    <main className="reveal">
      <section className="reveal-hero" style={{ background: companionColors(personaId).field }}>
        {personaId && <img src={`/avatars/${personaId}-cut.webp`} alt={name} />}
        <div className="reveal-title">
          <h1 lang="en">Great chat, {props.childName}!</h1>
          {view.english_turns > 0 && <p>这次你说了 {view.english_turns} 句英文</p>}
        </div>
      </section>

      <div className="reveal-body">
        <section className="reveal-stars">
          <h2>今天的星星</h2>
          {pending ? (
            <div className="reveal-wait">
              <LoaderCircle className="spin" size={24} />
              {gaveUp ? `${name} 还在整理，下次聊天前一定整理好` : `${name} 正在整理今天的星星…`}
            </div>
          ) : view.stars_full_before ? (
            <div className="reveal-star earned">
              <span className="full-stars" aria-hidden="true">
                {view.stars.map((s) => (
                  <Star key={s.kind} size={28} strokeWidth={1.6} />
                ))}
              </span>
              <div>
                <div className="star-name">今天的 3 颗星已经齐了</div>
                <div className="star-line">明天再来找 {name} 聊天吧</div>
              </div>
            </div>
          ) : (
            view.stars.map((s, i) => <StarRow key={s.kind} star={s} name={name} order={i} />)
          )}
        </section>

        {!pending && view.friendship && (
          <FriendCard change={view.friendship} />
        )}

        {view.analysis === "too_short" && <p className="reveal-note">今天聊得有点短，下次多讲讲你的事吧</p>}
        {view.fun_card && <FunCardEditor sessionId={view.session_id} card={view.fun_card} />}
        {view.highlight && (
          <section className="reveal-card">
            <h3>
              <Quote size={20} /> 你今天说得最棒的一句
            </h3>
            <p className="reveal-quote" lang="en">
              {view.highlight}
            </p>
          </section>
        )}
        {view.hook && (
          <section className="reveal-card">
            <h3>
              <MessageCircleQuestion size={20} /> 下次 {name} 想问你
            </h3>
            <p className="reveal-quote" lang="en">
              {view.hook}
            </p>
          </section>
        )}
        <CheckinHero checkin={view.checkin} />

        <div className="reveal-actions">
          <button className="reveal-home" onClick={props.onHome}>
            明天见
          </button>
          <button className="reveal-again" onClick={props.onContinue}>
            <Play size={18} strokeWidth={2.25} /> 继续聊
          </button>
        </div>
      </div>
    </main>
  );
}

function StarRow({ star, name, order }: { star: StarView; name: string; order: number }) {
  const delay = { "--delay": `${0.2 + order * REVEAL_STEP_S}s` } as CSSProperties;
  if (!star.earned) {
    return (
      <div className="reveal-star missing" style={delay}>
        <Star size={44} strokeWidth={1.6} />
        <div>
          <div className="star-name">{STAR_TITLE[star.kind]}</div>
          <div className="star-line">{starHint(star.kind, name)}</div>
        </div>
      </div>
    );
  }
  return (
    <div className={`reveal-star earned ${star.new ? "new" : ""}`} style={delay}>
      <Star size={44} strokeWidth={1.6} />
      <div className="star-text">
        <div className="star-name">
          {STAR_TITLE[star.kind]}
          {!star.new && <span className="star-earlier">今天早些时候拿到</span>}
        </div>
        {star.kind === "speak" ? (
          <div className="star-line">今天你回答了 {star.count} 次</div>
        ) : (
          <div className="star-quote" lang="en">
            “{star.quote}”
          </div>
        )}
      </div>
    </div>
  );
}

function FriendCard({ change }: { change: NonNullable<SettlementView["friendship"]> }) {
  const { before, after, name } = change;
  const gained = after.points - before.points;
  const levelUp = after.level > before.level;
  return (
    <section className="friend-card">
      <div className="friend-card-head">
        <span>{gained > 0 ? `和 ${name} 更熟了` : `和 ${name} 是${LEVEL_TITLE[after.level]}`}</span>
        <span lang="en" className="friend-card-lv">
          Lv {after.level}
          {gained > 0 && ` · +${gained}`}
        </span>
      </div>
      <SegmentBar cells={segments(before, after)} className="on-dark" />
      <span className="friend-card-note">
        {levelUp
          ? `解锁了一个新的小故事，下次 ${name} 会讲给你听`
          : nextStoryText(after, name, `${name} 会讲`)}
      </span>
    </section>
  );
}

function CheckinHero({ checkin }: { checkin: CheckinView }) {
  const togo = turnsToGo(checkin);
  return (
    <section className={`reveal-card checkin-hero ${checkin.today_done ? "lit" : ""}`}>
      <div className="flame">
        <Flame size={44} strokeWidth={2.2} />
      </div>
      <div className="stack tight">
        <p className="hero-title">{checkin.today_done ? "今天点亮啦！" : `再聊 ${togo} 轮就能点亮今天`}</p>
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
    <section className="reveal-fun">
      <p className="fun-label">
        <Sparkles size={18} /> 今天的趣事卡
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
        <h2 className="fun-title" lang="en">
          {title}
        </h2>
      )}
      <p className="fun-summary" lang="en">
        {card.summary}
      </p>
      <div className="row">
        <button className="pill" onClick={() => setEditing((v) => !v)}>
          <Pencil size={18} /> {editing ? "不改了" : "改标题"}
        </button>
        {kept && !editing ? (
          <span className="kept">
            <BookHeart size={20} /> 已收进趣事集
          </span>
        ) : (
          <button className="pill dark" onClick={keep}>
            <BookHeart size={20} /> {kept ? "保存新标题" : "收进趣事集"}
          </button>
        )}
      </div>
      {error && <p className="error">{error}</p>}
    </section>
  );
}

const FUN_COLORS = ["#fff", "#ff9354", "#c3b4ff", "#fff"];

/** 「我的」：伙伴相册、趣事集，以及首页收起来的入口（上次的结算、伙伴名字、退出登录）。 */
export function MePage(props: {
  childName: string;
  companion: string;
  onBack: () => void;
  onOpenLast: () => void;
  onEditCompanion: () => void;
  onLogout: () => void;
}) {
  const [cards, setCards] = useState<KeptCardView[] | null>(null);
  const [checkin, setCheckin] = useState<CheckinView | null>(null);
  const [friends, setFriends] = useState<FriendView[]>([]);
  const [open, setOpen] = useState<string | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    api<KeptCardView[]>("/api/me/fun-cards").then(setCards, (e) => setError(errorText(e)));
    api<CheckinView>("/api/me/checkin").then(setCheckin, () => setCheckin(null));
    api<MyStarsView>("/api/me/stars").then((v) => setFriends(v.friends), () => setFriends([]));
  }, []);
  const opened = friends.find((f) => f.persona_id === open);

  return (
    <main className="me-page">
      <header className="me-head">
        <button className="me-back" onClick={props.onBack} aria-label="回首页" title="回首页">
          <ArrowLeft size={20} strokeWidth={2.25} />
        </button>
        <h1 lang="en">{props.childName}</h1>
      </header>
      {checkin?.streak_at_risk && (
        <p className="makeup-note">
          <Ticket size={18} /> 昨天没聊，今天聊完会自动用补签卡，连续不会断
        </p>
      )}

      <section className="me-section">
        <h2>伙伴相册</h2>
        <div className="album">
          {friends.map((f) => (
            <button
              key={f.persona_id}
              className={`album-tile ${open === f.persona_id ? "open" : ""}`}
              onClick={() => setOpen((o) => (o === f.persona_id ? null : f.persona_id))}
              aria-expanded={open === f.persona_id}
            >
              <span className="album-photo" style={{ background: companionColors(f.persona_id).field }}>
                <img src={`/avatars/${f.persona_id}-cut.webp`} alt="" />
              </span>
              <span className="album-name">
                {f.name} · Lv{f.level}
              </span>
              <span className="album-count">{f.stories.length ? `${f.stories.length} 个小故事` : "还没解锁"}</span>
            </button>
          ))}
        </div>
        {opened && <StoryList friend={opened} />}
      </section>

      <section className="me-section">
        <div className="me-section-head">
          <h2>
            <BookOpen size={20} /> 趣事集
          </h2>
          {!!cards?.length && <span>{cards.length} 张</span>}
        </div>
        {error && <p className="error">{error}</p>}
        {cards?.length === 0 && <p className="me-empty">还没有收藏的趣事卡。聊完天在结算页点「收进趣事集」就会出现在这里。</p>}
        <div className="fun-grid">
          {cards?.map((c, i) => (
            <article key={c.session_id} className="fun-tile" style={{ background: FUN_COLORS[i % FUN_COLORS.length] }}>
              <span className="fun-date">{c.day.slice(5).replace("-", " 月 ")} 日</span>
              <span className="fun-tile-title" lang="en">
                {c.title}
              </span>
              <span className="fun-tile-summary" lang="en">
                {c.summary}
              </span>
            </article>
          ))}
        </div>
      </section>

      <section className="me-section me-links">
        {!!checkin?.total_days && (
          <button className="pill" onClick={props.onOpenLast}>
            <Sparkles size={18} /> 上次聊天的结算
          </button>
        )}
        <button className="pill" onClick={props.onEditCompanion}>
          <Pencil size={18} /> {props.companion} 的名字和介绍
        </button>
        <button className="pill" onClick={props.onLogout}>
          <LogOut size={18} /> 退出登录
        </button>
      </section>
    </main>
  );
}

/** 相册里点开一位伙伴：已解锁的小故事，英文引子加中文摘要。只看文字，不连语音 */
function StoryList({ friend }: { friend: FriendView }) {
  return (
    <div className="story-list">
      {friend.stories.length === 0 ? (
        <p className="me-empty">
          和 {friend.name} 聊天拿星星，再 {(friend.next_at ?? 0) - friend.points} 颗星就能解锁第一个小故事。
        </p>
      ) : (
        friend.stories.map((s) => (
          <article key={s.level} className="story-card">
            <img src={`/avatars/${friend.persona_id}-cut.webp`} alt="" style={{ background: companionColors(friend.persona_id).chip }} />
            <div>
              <span className="story-lv" lang="en">
                Lv{s.level}
              </span>
              <p className="story-en" lang="en">
                {s.en}
              </p>
              <p className="story-zh">{s.zh}</p>
            </div>
          </article>
        ))
      )}
    </div>
  );
}
