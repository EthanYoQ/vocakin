import { describe, expect, it } from "vitest";
import pool from "../../server/vocakin/data/topics.json";
import { TOPIC_ICONS, offerEndpoint } from "./topics";

describe("话题卡", () => {
  it("话题池里每个图标都登记在图标表里", () => {
    const cards = [pool.meet, pool.hook, ...Object.values(pool.persona).flat(), ...pool.general];
    const missing = cards.map((c) => c.icon).filter((name) => !(name in TOPIC_ICONS));
    expect(missing).toEqual([]);
  });

  it("点卡开聊时直连地址带上卡 id，随便聊不带", () => {
    expect(offerEndpoint("general.fly")).toBe("/api/offer?topic=general.fly");
    expect(offerEndpoint(null)).toBe("/api/offer");
  });
});
