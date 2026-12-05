import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DIRECT_TIMEOUT_MS, connectWithFallback, relayCloseText, relayUrl } from "./voiceRoute";

const never = () => new Promise<void>(() => {});

describe("connectWithFallback", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("直连按时连上就用直连，不碰备用线路", async () => {
    const relay = vi.fn(async () => {});
    await expect(connectWithFallback({ direct: async () => {}, relay })).resolves.toBe("direct");
    expect(relay).not.toHaveBeenCalled();
  });

  it("直连 5 秒没连上就改走备用线路", async () => {
    const relay = vi.fn(async () => {});
    const route = connectWithFallback({ direct: never, relay });
    await vi.advanceTimersByTimeAsync(DIRECT_TIMEOUT_MS - 1);
    expect(relay).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    await expect(route).resolves.toBe("relay");
    expect(relay).toHaveBeenCalledOnce();
  });

  it("直连出错不等超时，立即改走备用线路", async () => {
    const relay = vi.fn(async () => {});
    const route = connectWithFallback({ direct: async () => Promise.reject(new Error("ICE failed")), relay });
    await expect(route).resolves.toBe("relay");
    expect(vi.getTimerCount()).toBe(0);
  });

  it("超时后直连才连上，仍以备用线路为准", async () => {
    let lateConnect: () => void = () => {};
    const direct = () => new Promise<void>((resolve) => (lateConnect = resolve));
    const route = connectWithFallback({ direct, relay: async () => lateConnect() });
    await vi.advanceTimersByTimeAsync(DIRECT_TIMEOUT_MS);
    await expect(route).resolves.toBe("relay");
  });

  it("两条线路都失败时抛出备用线路的错误", async () => {
    const route = connectWithFallback({
      direct: async () => Promise.reject(new Error("direct")),
      relay: async () => Promise.reject(new Error("relay")),
    });
    await expect(route).rejects.toThrow("relay");
  });
});

describe("relayCloseText", () => {
  it("正常关闭不提示出错，异常关闭提示重新开始，其他错误不归它管", () => {
    expect(relayCloseText("websocket connection closed. Code: 1000")).toBeNull();
    expect(relayCloseText("websocket connection closed. Code: 1006")).toBe("语音连接断开了，请再点一次开始");
    expect(relayCloseText("Bot error")).toBeUndefined();
  });
});

describe("relayUrl", () => {
  it("HTTPS 页面用 wss，同一主机", () => {
    expect(relayUrl({ protocol: "https:", host: "vocakin.orz.md" })).toBe("wss://vocakin.orz.md/api/ws");
    expect(relayUrl({ protocol: "http:", host: "127.0.0.1:7860" })).toBe("ws://127.0.0.1:7860/api/ws");
  });

  it("点卡开聊时带上卡 id", () => {
    expect(relayUrl({ protocol: "https:", host: "a.b" }, "bengbeng.car_ride")).toBe("wss://a.b/api/ws?topic=bengbeng.car_ride");
  });
});
