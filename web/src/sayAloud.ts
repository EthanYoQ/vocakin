import { useCallback, useEffect, useRef, useState } from "react";

/** 浏览器自带的英文朗读。没有 speechSynthesis 或没有英文语音（中文版 Windows 常见）时 canSpeak 为 false */
export function useSayAloud(muteMic: (muted: boolean) => void) {
  const [voice, setVoice] = useState<SpeechSynthesisVoice | null>(null);
  const mute = useRef(muteMic);
  mute.current = muteMic;
  const restore = useRef<(() => void) | null>(null);

  useEffect(() => {
    const synth = typeof window === "undefined" ? undefined : window.speechSynthesis;
    if (!synth) return;
    // 语音列表是异步到的，第一次 getVoices() 常常是空的
    const pick = () => setVoice(synth.getVoices().find((v) => v.lang.toLowerCase().startsWith("en")) ?? null);
    pick();
    synth.addEventListener("voiceschanged", pick);
    return () => {
      synth.removeEventListener("voiceschanged", pick);
      synth.cancel();
      restore.current?.();
    };
  }, []);

  const say = useCallback(
    (text: string) => {
      if (!voice) return;
      const synth = window.speechSynthesis;
      synth.cancel();
      restore.current?.();
      // 系统朗读不经过页面的音频通路，回声消除管不到，不关麦伙伴会把它当成孩子说的话
      mute.current(true);
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        clearTimeout(fallback);
        restore.current = null;
        mute.current(false);
      };
      // 有的浏览器朗读被打断时不触发 end，兜底恢复麦克风
      const fallback = setTimeout(finish, 6000);
      restore.current = finish;
      const utterance = new SpeechSynthesisUtterance(text);
      utterance.voice = voice;
      utterance.lang = voice.lang;
      utterance.rate = 0.85;
      utterance.onend = finish;
      utterance.onerror = finish;
      synth.speak(utterance);
    },
    [voice],
  );

  const stop = useCallback(() => {
    window.speechSynthesis?.cancel();
    restore.current?.();
  }, []);

  return { canSpeak: voice !== null, say, stop };
}
