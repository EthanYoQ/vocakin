import { PipecatClient, RTVIEvent } from "@pipecat-ai/client-js";
import {
  PipecatClientAudio,
  PipecatClientProvider,
  usePipecatClient,
  usePipecatClientMediaTrack,
  useRTVIClientEvent,
} from "@pipecat-ai/client-react";
import { SmallWebRTCTransport } from "@pipecat-ai/small-webrtc-transport";
import {
  Captions,
  CaptionsOff,
  Hourglass,
  Lightbulb,
  MessageSquarePlus,
  Mic,
  Moon,
  Pause,
  PhoneOff,
  Play,
  Turtle,
  UserRound,
  Volume2,
} from "lucide-react";
import { type CSSProperties, type ReactNode, useCallback, useEffect, useReducer, useRef, useState } from "react";
import { ApiError, api, type ChildView, errorText, type MyStarsView, type TopicView, type WeekView } from "../api";
import { type AvatarKind, avatarReducer, initialAvatar } from "../avatar";
import { Companion3D } from "../companion/Companion3D";
import { CompanionSwitcher } from "../companion/CompanionSwitcher";
import { companionColors } from "../companion/registry";
import { TOPIC_COLORS, offerEndpoint, topicIcon, topicLabel } from "../topics";
import { MePage, SettlementPage } from "./Settlement";
import { FriendBadge, TodayStars } from "../Stars";
import { WeekDots } from "../WeekBlock";
import { useSayAloud } from "../sayAloud";
import { BOT_AUDIBLE_LEVEL, type StuckEvent, initialStuck, nextDeadline, sayThisFor, stuckReducer } from "../stuck";
import { ROUTE_LABEL, type Route, connectWithFallback, relayCloseText, relayUrl } from "../voiceRoute";

// paused：孩子很久没出声，会话已结束、不再计费，点继续就重新连（服务端按断线续聊接上刚才的话）
type Phase = "ready" | "connecting" | "live" | "paused" | "summary";
type HelpKind = "slower" | "simpler" | "start_for_me";
interface Line {
  speaker: "child" | "companion";
  text: string;
}

const HELP_BUTTONS: { kind: HelpKind; label: string; icon: ReactNode }[] = [
  { kind: "slower", label: "慢一点", icon: <Turtle size={20} strokeWidth={2.25} /> },
  { kind: "simpler", label: "说简单点", icon: <Lightbulb size={20} strokeWidth={2.25} /> },
  { kind: "start_for_me", label: "帮我起头", icon: <MessageSquarePlus size={20} strokeWidth={2.25} /> },
];

// 伙伴道别的话在浏览器里多播一会儿再断开，免得最后一个词被切掉；伙伴一直不开口也要按时暂停
const GOODBYE_TAIL_MS = 1500;
const GOODBYE_TIMEOUT_MS = 15_000;

const directClient = () => new PipecatClient({ transport: new SmallWebRTCTransport(), enableMic: true });

async function relayClient(): Promise<PipecatClient> {
  // 只在直连失败时才加载。默认的 DailyMediaManager 会从 Daily 的 CDN 下载脚本，备用线路正是给受限网络用的，
  // 所以换成只用浏览器 getUserMedia 的 WavMediaManager，录音采样率与服务端约定的 16k 一致
  const { WavMediaManager, WebSocketTransport } = await import("@pipecat-ai/websocket-transport");
  const transport = new WebSocketTransport({
    mediaManager: new WavMediaManager(512, 16000),
    recorderSampleRate: 16000,
  });
  return new PipecatClient({ transport, enableMic: true });
}

// 换线路就换一个 PipecatClient。switchClient 等 Provider 改为监听新客户端后才返回，免得漏掉开场白的事件
type SwitchClient = (next: PipecatClient) => Promise<void>;

interface PageProps {
  child: ChildView;
  onChangePersona: () => void;
  /** 在首页换了伙伴，需要重新拉孩子档案 */
  onSwitched: () => void;
  onLogout: () => void;
}

export function ChatPage(props: PageProps) {
  const [client, setClient] = useState(directClient);
  const swapped = useRef<(() => void) | null>(null);
  // 子组件（含 Provider）的 effect 先于这里执行，到这里 Provider 已经订阅了新客户端
  useEffect(() => {
    swapped.current?.();
    swapped.current = null;
  }, [client]);
  // 离开聊天页（点"退出"、换页面、关标签页）时结束会话，否则服务端会话和伙伴声音会在后台继续
  const current = useRef(client);
  current.current = client;
  useEffect(() => {
    const end = () => void current.current.disconnect().catch(() => {});
    window.addEventListener("pagehide", end);
    return () => {
      window.removeEventListener("pagehide", end);
      end();
    };
  }, []);
  const switchClient = useCallback<SwitchClient>(
    (next) =>
      new Promise((resolve) => {
        swapped.current = resolve;
        setClient(next);
      }),
    [],
  );
  return (
    <PipecatClientProvider client={client}>
      <ChatRoom {...props} switchClient={switchClient} />
      <PipecatClientAudio />
    </PipecatClientProvider>
  );
}

function ChatRoom(props: PageProps & { switchClient: SwitchClient }) {
  const { child, onChangePersona, onSwitched, onLogout, switchClient } = props;
  const client = usePipecatClient();
  const [phase, setPhase] = useState<Phase>("ready");
  const [route, setRoute] = useState<Route | null>(null);
  const [error, setError] = useState("");
  const [captionsOn, setCaptionsOn] = useState(false);
  const [lines, setLines] = useState<Line[]>([]);
  const [avatar, dispatch] = useReducer(avatarReducer, initialAvatar);
  const [stuck, dispatchStuck] = useReducer(stuckReducer, initialStuck);
  const [heard, setHeard] = useState<string | null>(null);
  const [showMe, setShowMe] = useState(false);
  const [topics, setTopics] = useState<TopicView[] | null>(null);
  const [stars, setStars] = useState<MyStarsView | null>(null);
  const [week, setWeek] = useState<WeekView | null>(null);
  // 深夜时段或今天时间用完：首页先说清楚。按钮不禁用，页面开过夜也能点，点的时候再问一次服务端
  const [closed, setClosed] = useState("");
  const [restOffered, setRestOffered] = useState(false);
  const [waveKey, setWaveKey] = useState(0);
  const greeted = useRef(false);
  const pausing = useRef(false);
  const voice = usePipecatClientMediaTrack("audio", "bot");
  const pushToTalk = child.turn_mode === "push_to_talk";
  const ready = phase === "ready";
  const live = phase === "live";
  const feed = (event: UntimedStuckEvent) => dispatchStuck({ ...event, at: Date.now() } as StuckEvent);
  const sayAloud = useSayAloud((muted) => {
    try {
      client?.enableMic(!muted);
    } catch {
      // 会话已经断开时开关麦会抛错，这时也没有需要保护的会话
    }
  });

  // 回到首页就重新取：刚聊完的会话分析结清后，第一张会换成新的悬念卡
  useEffect(() => {
    if (!ready) return;
    let alive = true;
    api<TopicView[]>("/api/me/topics").then(
      (cards) => alive && setTopics(cards),
      () => alive && setTopics([]),
    );
    api<MyStarsView>("/api/me/stars").then(
      (v) => alive && setStars(v),
      () => alive && setStars(null),
    );
    api<WeekView>("/api/me/week").then(
      (v) => alive && setWeek(v),
      () => alive && setWeek(null),
    );
    api("/api/session/preflight").then(
      () => alive && setClosed(""),
      (e) => alive && setClosed(e instanceof ApiError && (e.status === 403 || e.status === 429) ? e.message : ""),
    );
    return () => {
      alive = false;
    };
  }, [ready, child.persona_id]);

  // 卡住计时只挂一个定时器，到下一个期限再看一眼
  useEffect(() => {
    const due = nextDeadline(stuck);
    if (due === null) return;
    const timer = setTimeout(() => dispatchStuck({ type: "tick", at: Date.now() }), Math.max(0, due - Date.now()));
    return () => clearTimeout(timer);
  }, [stuck]);

  // 90 秒没出声：让伙伴道别，等它说完再暂停
  const away = live && stuck.prompt === "away";
  const [goodbyeDone, setGoodbyeDone] = useState(false);
  const goodbyeTimer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const finishGoodbyeIn = (ms: number) => {
    clearTimeout(goodbyeTimer.current);
    goodbyeTimer.current = setTimeout(() => setGoodbyeDone(true), ms);
  };
  // 只在进入道别时发一次；孩子在道别时开口，away 变回 false，这里撤掉暂停
  useEffect(() => {
    if (!away) return;
    send("away", {});
    sayAloud.stop();
    finishGoodbyeIn(GOODBYE_TIMEOUT_MS);
    return () => {
      clearTimeout(goodbyeTimer.current);
      setGoodbyeDone(false);
    };
  }, [away]);
  useEffect(() => {
    if (!away || !goodbyeDone || !client) return;
    pausing.current = true;
    void client.disconnect().catch(() => {});
  }, [away, goodbyeDone, client]);

  useRTVIClientEvent(RTVIEvent.UserStartedSpeaking, () => {
    dispatch({ type: "userStartedSpeaking" });
    feed({ type: "childStarted" });
  });
  useRTVIClientEvent(RTVIEvent.UserStoppedSpeaking, () => {
    dispatch({ type: "userStoppedSpeaking" });
    feed({ type: "childStopped" });
  });
  useRTVIClientEvent(RTVIEvent.BotStartedSpeaking, () => {
    dispatch({ type: "botStartedSpeaking" });
    feed({ type: "botStarted" });
    // 每次会话的开场白挥一次手
    if (!greeted.current) {
      greeted.current = true;
      setWaveKey((k) => k + 1);
    }
    setLines((ls) => [...ls, { speaker: "companion", text: "" }]);
  });
  useRTVIClientEvent(RTVIEvent.BotStoppedSpeaking, () => {
    dispatch({ type: "botStoppedSpeaking" });
    feed({ type: "botStopped" });
    if (away) finishGoodbyeIn(GOODBYE_TAIL_MS);
  });
  // 服务端说"伙伴说完了"时，音频可能还在浏览器里播；以浏览器里测到的音量为准
  useRTVIClientEvent(RTVIEvent.ClientBotAudioLevel, (level: number) => {
    if (level > BOT_AUDIBLE_LEVEL) feed({ type: "botAudible" });
  });
  useRTVIClientEvent(RTVIEvent.UserTranscript, (data) => {
    if (data.final) setLines((ls) => [...ls, { speaker: "child", text: data.text }]);
  });
  // 实时服务的伙伴文字是自带空格的增量（服务端 TTSTextFrame.includes_inter_frame_spaces），直接拼接
  useRTVIClientEvent(RTVIEvent.BotOutput, (data) => {
    setLines((ls) => {
      const last = ls.at(-1);
      if (last?.speaker === "companion") return [...ls.slice(0, -1), { ...last, text: last.text + data.text }];
      return [...ls, { speaker: "companion", text: data.text }];
    });
  });
  // 服务端的中文说明优先；通用 RTVI 错误只在还没有说明时显示
  useRTVIClientEvent(RTVIEvent.ServerMessage, (data) => {
    const msg = data as { kind?: string; message?: string };
    if ((msg.kind === "session_error" || msg.kind === "session_replaced") && msg.message) setError(msg.message);
    if (msg.kind === "rest_suggested") setRestOffered(true);
  });
  // 连接过程中直连失败会自己断开并报错，这些由 start 的 catch 统一处理，不打断回退
  useRTVIClientEvent(RTVIEvent.Error, (message) => {
    if (phase === "connecting") return;
    const text = (message.data as { error?: string } | undefined)?.error ?? "未知错误";
    const closed = relayCloseText(text);
    if (closed === null) return;
    setError((prev) => prev || closed || `语音服务出错：${text}`);
  });
  // 聊过天才进结算页；连接没建起来就回到首页；因为孩子走开而断开的停在暂停页
  useRTVIClientEvent(RTVIEvent.Disconnected, () => {
    if (phase === "connecting") return;
    const paused = pausing.current;
    pausing.current = false;
    setPhase((p) => (p !== "live" ? "ready" : paused ? "paused" : "summary"));
    dispatch({ type: "sessionEnded" });
    dispatchStuck({ type: "reset" });
    sayAloud.stop();
  });

  const start = async (topic: string | null = null) => {
    if (!client) return;
    setError("");
    setLines([]);
    setHeard(null);
    setRestOffered(false);
    dispatchStuck({ type: "reset" });
    greeted.current = false;
    setPhase("connecting");
    try {
      // 先预检，让"没配 key""今天时间用完"这类原因用中文显示，而不是 WebRTC 握手失败
      await api("/api/session/preflight");
      setClosed("");
      // 先单独要一次麦克风权限再计时，孩子慢慢点"允许"不会被误判成直连失败
      const permission = await navigator.mediaDevices.getUserMedia({ audio: true });
      permission.getTracks().forEach((t) => t.stop());
      const direct = directClient();
      await switchClient(direct);
      const used = await connectWithFallback({
        // 直连的麦克风初始化要从 c.daily.co 下载脚本，放进计时里：下载失败或卡住也改走备用线路
        direct: async () => {
          await direct.initDevices();
          await direct.connect({ webrtcRequestParams: { endpoint: offerEndpoint(topic) } });
        },
        relay: async () => {
          const relay = await relayClient();
          // 先让页面改听新客户端，再断开直连，直连迟到的断开和顶替事件就不会显示出来
          await switchClient(relay);
          await direct.disconnect().catch(() => {});
          await relay.connect({ wsUrl: relayUrl(window.location, topic) });
        },
      });
      setRoute(used);
      setPhase("live");
    } catch (e) {
      if (e instanceof ApiError && (e.status === 403 || e.status === 429)) setClosed(e.message);
      else setError(await startFailureText(e));
      setPhase("ready");
      // 连接中的断开事件被忽略了，这里补上收尾，免得形象停在"在说"
      dispatch({ type: "sessionEnded" });
    }
  };

  const stop = () => client?.disconnect();
  function send(type: string, data: Record<string, string>) {
    client?.sendClientMessage(type, data);
  }
  const name = child.persona_name ?? "伙伴";
  const childName = child.call_name ?? child.nickname;
  const switchCompanion = async (personaId: string) => {
    try {
      await api("/api/me/persona", { body: { persona_id: personaId } });
      setWaveKey((k) => k + 1);
      onSwitched();
    } catch (e) {
      setError(errorText(e));
    }
  };

  if (phase === "summary") {
    return (
      <SettlementPage
        companion={name}
        childName={childName}
        onContinue={() => start()}
        onHome={() => setPhase("ready")}
      />
    );
  }
  if (showMe && ready) {
    return (
      <MePage
        childName={childName}
        username={child.username}
        companion={name}
        currentPersona={child.persona_id ?? ""}
        onSwitchCompanion={async (id) => {
          await switchCompanion(id);
          setShowMe(false);
        }}
        onBack={() => setShowMe(false)}
        onOpenLast={() => {
          setShowMe(false);
          setPhase("summary");
        }}
        onEditCompanion={onChangePersona}
        onLogout={onLogout}
      />
    );
  }

  const help = (kind: HelpKind) => {
    send("help", { kind });
    dispatch({ type: "helpPressed" });
  };
  const lastLine = lines.filter((l) => l.text.trim()).at(-1);
  const showSayThis = live && stuck.prompt === "stuck";
  const sayThis = (text: string) => {
    setHeard(text);
    feed({ type: "tapped" });
    sayAloud.say(text);
  };

  const meInitial = childName.slice(0, 1).toUpperCase();
  const friend = stars?.friends.find((f) => f.persona_id === child.persona_id);
  // 首页和通话共用同一个舞台，Companion3D 始终挂在同一位置，点卡开聊时 3D 模型不会重新加载
  const field = { "--field": companionColors(child.persona_id ?? "").field } as CSSProperties;

  return (
    <main className={ready ? "chat home" : `chat call-screen ${showSayThis ? "stuck" : ""}`} style={field}>
      <section className={`call call-${avatar.kind} ${live ? "live" : ""}`}>
        <Companion3D
          personaId={child.persona_id ?? ""}
          label={name}
          state={avatar.kind}
          voice={voice}
          waveKey={waveKey}
        />
        {ready ? (
          <>
            <span className="home-brand">VocaKin</span>
            {week && <WeekDots week={week} />}
            <div className="home-id">
              <h1 className="home-name" style={{ "--fit": longestWord(name) } as CSSProperties}>
                {breakableName(name)}
              </h1>
              {friend && <FriendBadge friend={friend} />}
              {stars && (
                <div className="stage-stars">
                  <span>今天的星星</span>
                  <TodayStars earned={stars.today} size={34} />
                </div>
              )}
            </div>
            <CompanionSwitcher current={child.persona_id ?? ""} onSwitch={switchCompanion} />
          </>
        ) : (
          <header className="call-top">
            <button
              className="call-end"
              onClick={phase === "paused" ? () => setPhase("summary") : stop}
              aria-label="结束聊天"
              title="结束聊天"
            >
              <PhoneOff size={22} strokeWidth={2.25} />
            </button>
            <div className="call-title">
              <span className="call-name">{name}</span>
              <span className="call-state">
                <i />
                {live ? CALL_STATE[avatar.kind] : phase === "paused" ? "在等你回来" : "正在接通"}
              </span>
            </div>
            <button
              className={`call-cc ${captionsOn ? "on" : ""}`}
              onClick={() => setCaptionsOn((on) => !on)}
              aria-pressed={captionsOn}
              aria-label={captionsOn ? "字幕已打开" : "字幕已关闭"}
              title={captionsOn ? "关字幕" : "开字幕"}
            >
              {captionsOn ? <Captions size={22} strokeWidth={2.25} /> : <CaptionsOff size={22} strokeWidth={2.25} />}
            </button>
          </header>
        )}

        {captionsOn && lastLine && !ready && (
          <p className={`call-bubble ${lastLine.speaker}`} lang="en">
            {lastLine.speaker === "child" && <strong>{child.call_name ?? child.nickname}</strong>}
            {lastLine.text}
          </p>
        )}
      </section>

      {ready ? (
        <section className="home-panel">
          <div className="home-top">
            {stars && (
              <div className="panel-stars">
                <TodayStars earned={stars.today} size={30} />
                <span>今天的星星</span>
              </div>
            )}
            <button
              className="me-pill"
              onClick={() => setShowMe(true)}
              aria-label={`我的：${week ? `本周来了 ${week.days} 天，` : ""}伙伴相册、趣事集和设置`}
            >
              <span className="me-initial">{meInitial}</span>我的{week && ` · 本周 ${week.days} 天`}
            </button>
          </div>
          <div className="home-head">
            <h2>今天聊点什么？</h2>
            {topics && topics.length > 1 && <span className="swipe-hint">左右滑 · {topics.length} 张</span>}
          </div>
          {closed && (
            <p className="home-closed">
              <Moon size={22} strokeWidth={2.25} />
              {closed}
            </p>
          )}
          {error && error !== closed && <p className="error home-error">{error}</p>}
          {!!topics?.length && (
            <div className="topic-row">
              {topics.map((t) => {
                const Icon = topicIcon(t.icon);
                return (
                  <button
                    key={t.id}
                    className="topic-card"
                    style={{ background: TOPIC_COLORS[t.kind] }}
                    onClick={() => void start(t.id)}
                  >
                    <span className="topic-icon">
                      <Icon size={22} strokeWidth={2.25} />
                    </span>
                    <span className="topic-label">{topicLabel(t.kind, name)}</span>
                    <span className="topic-en" lang="en">
                      {t.title_en}
                    </span>
                    <span className="topic-zh">{t.title_zh}</span>
                  </button>
                );
              })}
            </div>
          )}
          <div className="home-actions">
            <button className="chat-free" onClick={() => void start()}>
              <Mic size={22} strokeWidth={2.25} /> 随便聊
            </button>
            <button className="me-round" onClick={() => setShowMe(true)} aria-label="我的：伙伴相册、趣事集和设置">
              <UserRound size={24} strokeWidth={2.25} />
            </button>
          </div>
        </section>
      ) : (
        <section className="call-panel">
          {error && <p className="error call-error">{error}</p>}
          {phase === "paused" ? (
            <div className="call-paused">
              <h2>先休息一下</h2>
              <p>{name} 在这儿等你，想聊了就点一下。</p>
              <button className="call-go" onClick={() => void start()}>
                <Play size={22} strokeWidth={2.25} /> 继续聊
              </button>
            </div>
          ) : (
            <>
              {live && restOffered && (
                <div className="rest-offer">
                  <h2>聊了好一会儿啦</h2>
                  <p>起来动一动、喝口水吧。想接着聊也可以。</p>
                  <div className="rest-actions">
                    <button onClick={stop}>
                      <Pause size={20} strokeWidth={2.25} /> 休息一下
                    </button>
                    <button className="dark" onClick={() => setRestOffered(false)}>
                      <Play size={20} strokeWidth={2.25} /> 接着聊
                    </button>
                  </div>
                </div>
              )}
              {live && !restOffered && (
                <div className="say-this">
                  <div className="say-head">
                    <h2>可以这样说</h2>
                    <span>{sayAloud.canSpeak ? "点一下听，再跟着念" : "照着念给伙伴听"}</span>
                  </div>
                  {showSayThis ? (
                    <div className="say-list">
                      {sayThisFor(child.level).map((text) => (
                        <button
                          key={text}
                          className={heard === text ? "on" : ""}
                          lang="en"
                          onClick={() => sayThis(text)}
                        >
                          {sayAloud.canSpeak && <Volume2 size={20} strokeWidth={2.25} />}
                          {text}
                        </button>
                      ))}
                    </div>
                  ) : (
                    <p className="say-idle">不知道怎么接也没关系，安静一会儿，这里会出现几句可以说的话。</p>
                  )}
                </div>
              )}
              {pushToTalk && (
                <HoldButton
                  className="call-ptt"
                  disabled={!live}
                  onPress={() => {
                    send("push_to_talk", { state: "start" });
                    dispatch({ type: "userStartedSpeaking" });
                    feed({ type: "holdStarted", hold: "ptt" });
                  }}
                  onRelease={() => {
                    send("push_to_talk", { state: "stop" });
                    dispatch({ type: "userStoppedSpeaking" });
                    feed({ type: "holdEnded", hold: "ptt" });
                  }}
                >
                  <Mic size={22} strokeWidth={2.25} /> 按住说话
                </HoldButton>
              )}
              <div className="help-grid">
                {HELP_BUTTONS.map((b) => (
                  <button
                    key={b.kind}
                    className={b.kind === "start_for_me" && showSayThis ? "lit" : ""}
                    disabled={!live}
                    onClick={() => help(b.kind)}
                  >
                    {b.icon}
                    {b.label}
                  </button>
                ))}
                <HoldButton
                  disabled={!live}
                  onPress={() => {
                    send("think", { state: "start" });
                    dispatch({ type: "thinkPressed" });
                    feed({ type: "holdStarted", hold: "think" });
                  }}
                  onRelease={() => {
                    send("think", { state: "stop" });
                    dispatch({ type: "thinkReleased" });
                    feed({ type: "holdEnded", hold: "think" });
                  }}
                >
                  <Hourglass size={20} strokeWidth={2.25} />
                  按住想想
                </HoldButton>
              </div>
            </>
          )}
          {live && route && <p className="call-route">语音线路：{ROUTE_LABEL[route]}</p>}
        </section>
      )}
    </main>
  );
}

type UntimedStuckEvent = StuckEvent extends infer E ? (E extends { at: number } ? Omit<E, "at"> : never) : never;

// 通话顶部的状态只分三种，孩子看得懂：伙伴在听、在想、在说
const CALL_STATE: Record<AvatarKind, string> = {
  idle: "在听你说",
  listening: "在听你说",
  thinking: "在想",
  encouraging: "在想",
  speaking: "在说",
};

// 拼起来的英文名（BengBeng）在大写处允许折行，稿子里就是 Beng / Beng 两行
function breakableName(name: string): ReactNode {
  const parts = name.split(/(?<=[a-z])(?=[A-Z])/);
  return parts.flatMap((part, i) => (i ? [<wbr key={i} />, part] : [part]));
}

// 孩子给伙伴起的名字可能是一个很长的词（Bengbeng），大字按最长的词缩小到一行放得下，而不是从词中间折断
function longestWord(name: string): number {
  return Math.max(...name.split(/\s+|(?<=[a-z])(?=[A-Z])/).map((w) => w.length), 1);
}

function HoldButton(props: {
  children: ReactNode;
  disabled: boolean;
  className?: string;
  onPress: () => void;
  onRelease: () => void;
}) {
  const [held, setHeld] = useState(false);
  const release = () => {
    if (!held) return;
    setHeld(false);
    props.onRelease();
  };
  return (
    <button
      className={`${props.className ?? ""} ${held ? "held" : ""}`}
      disabled={props.disabled}
      onPointerDown={() => {
        setHeld(true);
        props.onPress();
      }}
      onPointerUp={release}
      onPointerLeave={release}
      onPointerCancel={release}
    >
      {props.children}
    </button>
  );
}

// 两条线路都没连上时，再问一次预检：多半是网络问题，但也可能刚好用完时间或 key 被改了
async function startFailureText(e: unknown): Promise<string> {
  if (e instanceof ApiError) return e.message;
  if (e instanceof DOMException && (e.name === "NotAllowedError" || e.name === "NotFoundError")) {
    return "需要麦克风才能聊天，请允许浏览器使用麦克风后再试";
  }
  try {
    await api("/api/session/preflight");
    return `语音连接没有建立起来，请检查网络后再试（${errorText(e)}）`;
  } catch (again) {
    return errorText(again);
  }
}
