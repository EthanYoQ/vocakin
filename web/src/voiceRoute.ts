// 语音线路：先走 WebRTC 直连，连不上时改走 WebSocket 备用线路。

export type Route = "direct" | "relay";

export const ROUTE_LABEL: Record<Route, string> = { direct: "直连", relay: "备用" };

// 从发出 offer 到伙伴就绪的上限。大陆到韩国 UDP 被限时，ICE 通常要等 30 秒才判定失败，不值得让孩子干等
export const DIRECT_TIMEOUT_MS = 5000;

export interface RouteAttempts {
  // 各自负责完成连接；relay 还要先放下直连那次尝试（断开、不再接收它的事件）
  direct: () => Promise<void>;
  relay: () => Promise<void>;
}

class DirectTimeout extends Error {}

export async function connectWithFallback(attempts: RouteAttempts, timeoutMs = DIRECT_TIMEOUT_MS): Promise<Route> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new DirectTimeout()), timeoutMs);
  });
  try {
    await Promise.race([attempts.direct(), timeout]);
    return "direct";
  } catch {
    // 超时或直连出错都改走备用线路；备用线路的错误才交给调用方
  } finally {
    clearTimeout(timer);
  }
  await attempts.relay();
  return "relay";
}

export function relayUrl(location: { protocol: string; host: string }, topic: string | null = null): string {
  const query = topic ? `?topic=${encodeURIComponent(topic)}` : "";
  return `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/ws${query}`;
}

const NORMAL_CLOSE = new Set([1000, 1001, 1005]);

// 备用线路的连接被关闭时，websocket-transport 统一报成致命错误 "websocket connection closed. Code: N"。
// 正常收尾（到时、点结束、被新会话顶替）不算出错，返回 null；其他关闭码提示重新开始。不是关闭事件返回 undefined。
export function relayCloseText(error: string): string | null | undefined {
  const m = /^websocket connection closed\. Code: (\d+)/.exec(error);
  if (!m) return undefined;
  return NORMAL_CLOSE.has(Number(m[1])) ? null : "语音连接断开了，请再点一次开始";
}
