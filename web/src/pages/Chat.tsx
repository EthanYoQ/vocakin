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
  LifeBuoy,
  Lightbulb,
  MessageSquarePlus,
  Mic,
  PhoneOff,
  Play,
  Turtle,
  X,
} from "lucide-react";
import { type ReactNode, useCallback, useEffect, useReducer, useRef, useState } from "react";
import { ApiError, api, type ChildView, errorText } from "../api";
import { AVATAR_LABELS, avatarReducer, initialAvatar } from "../avatar";
import { Companion3D } from "../companion/Companion3D";
import { CompanionSwitcher } from "../companion/CompanionSwitcher";
import { FunCardsPage, HomeStats, SettlementPage } from "./Settlement";
import { ROUTE_LABEL, type Route, connectWithFallback, relayCloseText, relayUrl } from "../voiceRoute";

type Phase = "ready" | "connecting" | "live" | "summary";
type HelpKind = "slower" | "simpler" | "start_for_me";
interface Line {
  speaker: "child" | "companion";
  text: string;
}

const HELP_BUTTONS: { kind: HelpKind; label: string; icon: ReactNode }[] = [
  { kind: "slower", label: "慢一点", icon: <Turtle size={18} /> },
  { kind: "simpler", label: "换简单点说", icon: <Lightbulb size={18} /> },
  { kind: "start_for_me", label: "帮我起个头", icon: <MessageSquarePlus size={18} /> },
];

const directClient = () => new PipecatClient({ transport: new SmallWebRTCTransport(), enableMic: true });

async function relayClient(): Promise<PipecatClient> {
  // 只在直连失败时才加载。默认的 DailyMediaManager 会从 Daily 的 CDN 下载脚本，备用线路正是给受限网络用的，
  // 所以换成只用浏览器 getUserMedia 的 WavMediaManager，录音采样率与服务端约定的 16k 一致
  const { WavMediaManager, WebSocketTransport } = await import("@pipecat-ai/websocket-transport");
  const transport = new WebSocketTransport({ mediaManager: new WavMediaManager(512, 16000), recorderSampleRate: 16000 });
  return new PipecatClient({ transport, enableMic: true });
}

// 换线路就换一个 PipecatClient。switchClient 等 Provider 改为监听新客户端后才返回，免得漏掉开场白的事件
type SwitchClient = (next: PipecatClient) => Promise<void>;

interface PageProps {
  child: ChildView;
  onChangePersona: () => void;
  /** 在首页换了伙伴，需要重新拉孩子档案 */
  onSwitched: () => void;
}

export function ChatPage({ child, onChangePersona, onSwitched }: PageProps) {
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
      <ChatRoom child={child} onChangePersona={onChangePersona} onSwitched={onSwitched} switchClient={switchClient} />
      <PipecatClientAudio />
    </PipecatClientProvider>
  );
}

function ChatRoom(props: PageProps & { switchClient: SwitchClient }) {
  const { child, onChangePersona, onSwitched, switchClient } = props;
  const client = usePipecatClient();
  const [phase, setPhase] = useState<Phase>("ready");
  const [route, setRoute] = useState<Route | null>(null);
  const [error, setError] = useState("");
  const [captionsOn, setCaptionsOn] = useState(false);
  const [lines, setLines] = useState<Line[]>([]);
  const [avatar, dispatch] = useReducer(avatarReducer, initialAvatar);
  const [showCards, setShowCards] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const [waveKey, setWaveKey] = useState(0);
  const greeted = useRef(false);
  const voice = usePipecatClientMediaTrack("audio", "bot");
  const pushToTalk = child.turn_mode === "push_to_talk";

  useRTVIClientEvent(RTVIEvent.UserStartedSpeaking, () => dispatch({ type: "userStartedSpeaking" }));
  useRTVIClientEvent(RTVIEvent.UserStoppedSpeaking, () => dispatch({ type: "userStoppedSpeaking" }));
  useRTVIClientEvent(RTVIEvent.BotStartedSpeaking, () => {
    dispatch({ type: "botStartedSpeaking" });
    // 每次会话的开场白挥一次手
    if (!greeted.current) {
      greeted.current = true;
      setWaveKey((k) => k + 1);
    }
    setLines((ls) => [...ls, { speaker: "companion", text: "" }]);
  });
  useRTVIClientEvent(RTVIEvent.BotStoppedSpeaking, () => dispatch({ type: "botStoppedSpeaking" }));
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
  });
  // 连接过程中直连失败会自己断开并报错，这些由 start 的 catch 统一处理，不打断回退
  useRTVIClientEvent(RTVIEvent.Error, (message) => {
    if (phase === "connecting") return;
    const text = (message.data as { error?: string } | undefined)?.error ?? "未知错误";
    const closed = relayCloseText(text);
    if (closed === null) return;
    setError((prev) => prev || closed || `语音服务出错：${text}`);
  });
  // 聊过天才进结算页；连接没建起来就回到首页
  useRTVIClientEvent(RTVIEvent.Disconnected, () => {
    if (phase === "connecting") return;
    setPhase((p) => (p === "live" ? "summary" : "ready"));
    dispatch({ type: "sessionEnded" });
  });

  const start = async () => {
    if (!client) return;
    setError("");
    setLines([]);
    setHelpOpen(false);
    greeted.current = false;
    setPhase("connecting");
    try {
      // 先预检，让"没配 key""今天时间用完"这类原因用中文显示，而不是 WebRTC 握手失败
      await api("/api/session/preflight");
      // 先单独要一次麦克风权限再计时，孩子慢慢点"允许"不会被误判成直连失败
      const permission = await navigator.mediaDevices.getUserMedia({ audio: true });
      permission.getTracks().forEach((t) => t.stop());
      const direct = directClient();
      await switchClient(direct);
      const used = await connectWithFallback({
        // 直连的麦克风初始化要从 c.daily.co 下载脚本，放进计时里：下载失败或卡住也改走备用线路
        direct: async () => {
          await direct.initDevices();
          await direct.connect({ webrtcRequestParams: { endpoint: "/api/offer" } });
        },
        relay: async () => {
          const relay = await relayClient();
          // 先让页面改听新客户端，再断开直连，直连迟到的断开和顶替事件就不会显示出来
          await switchClient(relay);
          await direct.disconnect().catch(() => {});
          await relay.connect({ wsUrl: relayUrl(window.location) });
        },
      });
      setRoute(used);
      setPhase("live");
    } catch (e) {
      setError(await startFailureText(e));
      setPhase("ready");
      // 连接中的断开事件被忽略了，这里补上收尾，免得形象停在"在说"
      dispatch({ type: "sessionEnded" });
    }
  };

  const stop = () => client?.disconnect();
  const send = (type: string, data: Record<string, string>) => client?.sendClientMessage(type, data);
  const live = phase === "live";
  const name = child.persona_name ?? "伙伴";

  if (phase === "summary") {
    return <SettlementPage companion={name} onContinue={start} onHome={() => setPhase("ready")} />;
  }
  if (showCards && phase === "ready") return <FunCardsPage onBack={() => setShowCards(false)} />;

  const help = (kind: HelpKind) => {
    send("help", { kind });
    dispatch({ type: "helpPressed" });
    setHelpOpen(false);
  };
  const lastLine = lines.filter((l) => l.text.trim()).at(-1);

  return (
    <main className="page chat">
      {phase === "ready" && <HomeStats onOpenCards={() => setShowCards(true)} onOpenLast={() => setPhase("summary")} />}
      <section className={`call call-${avatar.kind} ${live ? "live" : ""}`}>
        <Companion3D
          personaId={child.persona_id ?? ""}
          label={name}
          state={avatar.kind}
          voice={voice}
          waveKey={waveKey}
        />
        <header className="call-top">
          {phase === "ready" ? (
            <CompanionSwitcher
              current={child.persona_id ?? ""}
              currentName={name}
              onEdit={onChangePersona}
              onSwitch={async (personaId) => {
                try {
                  await api("/api/me/persona", { body: { persona_id: personaId } });
                  setWaveKey((k) => k + 1);
                  onSwitched();
                } catch (e) {
                  setError(errorText(e));
                }
              }}
            />
          ) : (
            <span className="call-name">{name}</span>
          )}
          {live && <span className="call-state">{AVATAR_LABELS[avatar.kind]}</span>}
          <span className="spacer" />
          <button
            className="round soft"
            onClick={() => setCaptionsOn((on) => !on)}
            aria-label={captionsOn ? "关字幕" : "开字幕"}
            title={captionsOn ? "关字幕" : "开字幕"}
          >
            {captionsOn ? <CaptionsOff size={20} /> : <Captions size={20} />}
          </button>
        </header>

        {captionsOn && lastLine && (
          <p className={`call-caption ${lastLine.speaker}`}>
            <strong>{lastLine.speaker === "child" ? (child.call_name ?? child.nickname) : name}</strong>
            {lastLine.text}
          </p>
        )}

        {helpOpen && live && (
          <div className="help-tray" role="menu">
            {HELP_BUTTONS.map((b) => (
              <button key={b.kind} role="menuitem" onClick={() => help(b.kind)}>
                {b.icon} {b.label}
              </button>
            ))}
            <HoldButton
              disabled={false}
              onPress={() => {
                send("think", { state: "start" });
                dispatch({ type: "thinkPressed" });
              }}
              onRelease={() => {
                send("think", { state: "stop" });
                dispatch({ type: "thinkReleased" });
              }}
            >
              <Hourglass size={18} /> 按住：等我想想
            </HoldButton>
          </div>
        )}

        <footer className="call-bar">
          {live ? (
            <>
              <button key="end" className="round end" onClick={stop} aria-label="结束" title="结束">
                <PhoneOff size={22} />
              </button>
              {pushToTalk ? (
                <HoldButton
                  className="mic-orb"
                  disabled={false}
                  onPress={() => {
                    send("push_to_talk", { state: "start" });
                    dispatch({ type: "userStartedSpeaking" });
                  }}
                  onRelease={() => {
                    send("push_to_talk", { state: "stop" });
                    dispatch({ type: "userStoppedSpeaking" });
                  }}
                >
                  <Mic size={30} />
                  <span className="mic-hint">按住说话</span>
                </HoldButton>
              ) : (
                <div className="mic-orb" aria-label="麦克风已打开，直接说就行">
                  <Mic size={30} />
                  <span className="mic-hint">直接说就行</span>
                </div>
              )}
              <button
                className={`round soft ${helpOpen ? "on" : ""}`}
                onClick={() => setHelpOpen((o) => !o)}
                aria-label="需要帮忙"
                title="需要帮忙"
              >
                {helpOpen ? <X size={22} /> : <LifeBuoy size={22} />}
              </button>
            </>
          ) : (
            <>
              <button className="call-start" onClick={start} disabled={phase === "connecting"}>
                <Play size={22} /> {phase === "connecting" ? "正在接通" : `和 ${name} 聊天`}
              </button>
            </>
          )}
        </footer>
      </section>
      {error && <p className="error call-error">{error}</p>}
      {live && route && <p className="muted route">语音线路：{ROUTE_LABEL[route]}</p>}
    </main>
  );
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
