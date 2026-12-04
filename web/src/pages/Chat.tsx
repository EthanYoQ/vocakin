import { PipecatClient, RTVIEvent } from "@pipecat-ai/client-js";
import {
  PipecatClientAudio,
  PipecatClientProvider,
  usePipecatClient,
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
  Play,
  Repeat,
  Square,
  Turtle,
} from "lucide-react";
import { type ReactNode, useMemo, useReducer, useState } from "react";
import { api, type ChildView, errorText } from "../api";
import { avatarReducer, initialAvatar } from "../avatar";
import { PersonaPortrait } from "../Portrait";
import { FunCardsPage, HomeStats, SettlementPage } from "./Settlement";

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

export function ChatPage({ child, onChangePersona }: { child: ChildView; onChangePersona: () => void }) {
  const client = useMemo(() => new PipecatClient({ transport: new SmallWebRTCTransport(), enableMic: true }), []);
  return (
    <PipecatClientProvider client={client}>
      <ChatRoom child={child} onChangePersona={onChangePersona} />
      <PipecatClientAudio />
    </PipecatClientProvider>
  );
}

function ChatRoom({ child, onChangePersona }: { child: ChildView; onChangePersona: () => void }) {
  const client = usePipecatClient();
  const [phase, setPhase] = useState<Phase>("ready");
  const [error, setError] = useState("");
  const [captionsOn, setCaptionsOn] = useState(false);
  const [lines, setLines] = useState<Line[]>([]);
  const [avatar, dispatch] = useReducer(avatarReducer, initialAvatar);
  const [showCards, setShowCards] = useState(false);
  const pushToTalk = child.turn_mode === "push_to_talk";

  useRTVIClientEvent(RTVIEvent.UserStartedSpeaking, () => dispatch({ type: "userStartedSpeaking" }));
  useRTVIClientEvent(RTVIEvent.UserStoppedSpeaking, () => dispatch({ type: "userStoppedSpeaking" }));
  useRTVIClientEvent(RTVIEvent.BotStartedSpeaking, () => {
    dispatch({ type: "botStartedSpeaking" });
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
  useRTVIClientEvent(RTVIEvent.Error, (message) => {
    const data = message.data as { error?: string } | undefined;
    setError((prev) => prev || `语音服务出错：${data?.error ?? "未知错误"}`);
  });
  // 聊过天才进结算页；连接没建起来就回到首页
  useRTVIClientEvent(RTVIEvent.Disconnected, () => {
    setPhase((p) => (p === "live" ? "summary" : "ready"));
    dispatch({ type: "sessionEnded" });
  });

  const start = async () => {
    if (!client) return;
    setError("");
    setLines([]);
    setPhase("connecting");
    try {
      // 先预检，让"没配 key""今天时间用完"这类原因用中文显示，而不是 WebRTC 握手失败
      await api("/api/session/preflight");
      await client.connect({ webrtcRequestParams: { endpoint: "/api/offer" } });
      setPhase("live");
    } catch (e) {
      setError(errorText(e));
      setPhase("ready");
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

  return (
    <main className="page chat">
      {phase === "ready" && <HomeStats onOpenCards={() => setShowCards(true)} onOpenLast={() => setPhase("summary")} />}
      <section className="stage">
        <PersonaPortrait personaId={child.persona_id ?? ""} label={name} state={avatar.kind} />
        <div className="row">
          {live ? (
            <button className="danger" onClick={stop}>
              <Square size={18} /> 结束
            </button>
          ) : (
            <button className="primary big" onClick={start} disabled={phase === "connecting"}>
              <Play size={20} /> {phase === "connecting" ? "连接中" : `和 ${name} 聊天`}
            </button>
          )}
          <button onClick={() => setCaptionsOn((on) => !on)}>
            {captionsOn ? <CaptionsOff size={18} /> : <Captions size={18} />} {captionsOn ? "关字幕" : "开字幕"}
          </button>
          {!live && (
            <button className="ghost" onClick={onChangePersona}>
              <Repeat size={18} /> 换伙伴
            </button>
          )}
        </div>
        {error && <p className="error">{error}</p>}
      </section>

      <section className="row helpers">
        {HELP_BUTTONS.map((b) => (
          <button
            key={b.kind}
            disabled={!live}
            onClick={() => {
              send("help", { kind: b.kind });
              dispatch({ type: "helpPressed" });
            }}
          >
            {b.icon} {b.label}
          </button>
        ))}
        <HoldButton
          disabled={!live}
          onPress={() => {
            send("think", { state: "start" });
            dispatch({ type: "thinkPressed" });
          }}
          onRelease={() => {
            send("think", { state: "stop" });
            dispatch({ type: "thinkReleased" });
          }}
        >
          <Hourglass size={18} /> 等我想想
        </HoldButton>
        {pushToTalk && (
          <HoldButton
            className="primary"
            disabled={!live}
            onPress={() => {
              send("push_to_talk", { state: "start" });
              dispatch({ type: "userStartedSpeaking" });
            }}
            onRelease={() => {
              send("push_to_talk", { state: "stop" });
              dispatch({ type: "userStoppedSpeaking" });
            }}
          >
            <Mic size={18} /> 按住说话
          </HoldButton>
        )}
      </section>

      {captionsOn && (
        <section className="card captions">
          {lines.length === 0 && <p className="muted">字幕会显示在这里</p>}
          {lines.filter((l) => l.text.trim()).map((l, i) => (
            <p key={i} className={l.speaker}>
              <strong>{l.speaker === "child" ? child.nickname : name}：</strong>
              {l.text}
            </p>
          ))}
        </section>
      )}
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
