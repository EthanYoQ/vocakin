// 今日话题卡：图标表、卡片颜色和角标文字。卡的内容来自 GET /api/me/topics。
import {
  Bed,
  Bike,
  Bird,
  BookOpen,
  Bug,
  Building2,
  Cake,
  Calendar,
  Car,
  Cat,
  Clapperboard,
  Clock,
  CloudRain,
  Cog,
  Cookie,
  Dog,
  Egg,
  Feather,
  Fish,
  Gamepad2,
  Hand,
  Heart,
  History,
  Hourglass,
  IceCreamCone,
  Leaf,
  Lightbulb,
  type LucideIcon,
  Map as MapIcon,
  MapPin,
  MessageCircle,
  Moon,
  Palette,
  Puzzle,
  Rabbit,
  Rocket,
  Sandwich,
  School,
  ScrollText,
  Snowflake,
  Sofa,
  Soup,
  Sparkles,
  Sprout,
  Sun,
  Trees,
  Umbrella,
  Wind,
  Zap,
} from "lucide-react";
import type { TopicKind } from "./api";

// 静态表而不是按名字动态导入整个图标库；话题池加了新图标要在这里登记，topics.test.ts 会检查
export const TOPIC_ICONS: Record<string, LucideIcon> = {
  bed: Bed,
  bike: Bike,
  bird: Bird,
  "book-open": BookOpen,
  bug: Bug,
  "building-2": Building2,
  cake: Cake,
  calendar: Calendar,
  car: Car,
  cat: Cat,
  clapperboard: Clapperboard,
  clock: Clock,
  "cloud-rain": CloudRain,
  cog: Cog,
  cookie: Cookie,
  dog: Dog,
  egg: Egg,
  feather: Feather,
  fish: Fish,
  "gamepad-2": Gamepad2,
  hand: Hand,
  heart: Heart,
  history: History,
  hourglass: Hourglass,
  "ice-cream-cone": IceCreamCone,
  leaf: Leaf,
  lightbulb: Lightbulb,
  map: MapIcon,
  "map-pin": MapPin,
  moon: Moon,
  palette: Palette,
  puzzle: Puzzle,
  rabbit: Rabbit,
  rocket: Rocket,
  sandwich: Sandwich,
  school: School,
  "scroll-text": ScrollText,
  snowflake: Snowflake,
  sofa: Sofa,
  soup: Soup,
  sparkles: Sparkles,
  sprout: Sprout,
  sun: Sun,
  trees: Trees,
  umbrella: Umbrella,
  wind: Wind,
  zap: Zap,
};

export const topicIcon = (name: string): LucideIcon => TOPIC_ICONS[name] ?? MessageCircle;

export const TOPIC_COLORS: Record<TopicKind, string> = {
  hook: "#ff9354",
  persona: "#7fd0a1",
  general: "#c3b4ff",
};

export function topicLabel(kind: TopicKind, companion: string): string {
  if (kind === "hook") return "接着上次";
  if (kind === "persona") return `${companion} 想问你`;
  return "今天的小问题";
}

/** 直连的开聊地址。点卡开聊时带上卡 id，服务端按 id 取开场说明 */
export function offerEndpoint(topic: string | null): string {
  return topic ? `/api/offer?topic=${encodeURIComponent(topic)}` : "/api/offer";
}
