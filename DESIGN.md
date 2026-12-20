---
version: alpha
name: VocaKin Picture Book
description: >-
  Visual system for VocaKin (https://vocakin.orz.md/), an AI English speaking
  companion for primary-school kids. The child-facing app uses flat picture-book
  color blocks, 2px ink outlines and big rounded touch targets. The parent console
  is a quieter warm-paper admin UI. Source of truth is web/src/styles.css,
  web/src/topics.ts and web/src/companion/registry.ts.
colors:
  primary: "#17233b"
  on-primary: "#ffffff"
  ink-mute: "#5b6578"
  ink-soft: "#3d4860"
  surface: "#ffffff"
  sun: "#ffd56b"
  star: "#ffc53d"
  coral: "#ff9354"
  mint: "#7fd0a1"
  lilac: "#c3b4ff"
  lilac-soft: "#e9e4ff"
  cream: "#fff4d1"
  mist: "#eef1f6"
  cloud: "#f3f5f9"
  dash: "#c9cfda"
  error-soft: "#ffe1d9"
  on-error-soft: "#8a2a17"
  field:
    bengbeng: "#9fd3f0"
    sprite: "#b8e3b0"
    elder: "#ffc4b8"
    heidou: "#c9b8f5"
    huihui: "#f5d98c"
    chunjuan: "#9fdcd3"
  chip:
    bengbeng: "#cde9f8"
    sprite: "#c9ecc4"
    elder: "#ffd6cf"
    heidou: "#ddd2fa"
    huihui: "#fae8bb"
    chunjuan: "#c9ece6"
  parent:
    background: "#f6f4ef"
    text: "#1f2430"
    accent: "#2f7d6d"
    accent-soft: "#dcefe9"
    line: "#e2ded5"
    warn: "#b3412f"
    muted: "#6b7080"
    sun-soft: "#fff1da"
    on-sun-soft: "#7a5a12"
    tile: "#faf8f4"
typography:
  display-xl:
    fontFamily: Bricolage Grotesque
    fontSize: 96px
    fontWeight: 800
    lineHeight: 0.95
    letterSpacing: -0.04em
  display-lg:
    fontFamily: Bricolage Grotesque
    fontSize: 76px
    fontWeight: 800
    lineHeight: 0.9
    letterSpacing: -0.045em
  display-md:
    fontFamily: Bricolage Grotesque
    fontSize: 52px
    fontWeight: 800
    lineHeight: 0.95
    letterSpacing: -0.04em
  headline-lg:
    fontFamily: Bricolage Grotesque
    fontSize: 40px
    fontWeight: 800
    lineHeight: 0.98
    letterSpacing: -0.035em
  headline-md:
    fontFamily: Bricolage Grotesque
    fontSize: 32px
    fontWeight: 800
    lineHeight: 1.05
    letterSpacing: -0.03em
  topic-en:
    fontFamily: Bricolage Grotesque
    fontSize: 24px
    fontWeight: 800
    lineHeight: 1.05
    letterSpacing: -0.02em
  brand:
    fontFamily: Bricolage Grotesque
    fontSize: 20px
    fontWeight: 800
    lineHeight: 1
    letterSpacing: -0.02em
  speech:
    fontFamily: Bricolage Grotesque
    fontSize: 19px
    fontWeight: 700
    lineHeight: 1.25
  say-option:
    fontFamily: Bricolage Grotesque
    fontSize: 17px
    fontWeight: 700
    lineHeight: 1.2
  title-zh:
    fontFamily: PingFang SC
    fontSize: 22px
    fontWeight: 900
    lineHeight: 1.2
    letterSpacing: -0.01em
  section-zh:
    fontFamily: PingFang SC
    fontSize: 17px
    fontWeight: 900
    lineHeight: 1.3
  button-zh:
    fontFamily: PingFang SC
    fontSize: 18px
    fontWeight: 900
    lineHeight: 1
  body-zh:
    fontFamily: PingFang SC
    fontSize: 15px
    fontWeight: 700
    lineHeight: 1.5
  note-zh:
    fontFamily: PingFang SC
    fontSize: 14px
    fontWeight: 500
    lineHeight: 1.6
  label-zh:
    fontFamily: PingFang SC
    fontSize: 12px
    fontWeight: 700
    lineHeight: 1.3
  parent-title:
    fontFamily: system-ui
    fontSize: 24px
    fontWeight: 700
    lineHeight: 1.25
  parent-body:
    fontFamily: system-ui
    fontSize: 14px
    fontWeight: 400
    lineHeight: 1.6
  parent-label:
    fontFamily: system-ui
    fontSize: 13px
    fontWeight: 600
    lineHeight: 1.4
rounded:
  xs: 2px
  sm: 6px
  md: 12px
  lg: 16px
  card: 18px
  xl: 20px
  2xl: 22px
  sheet: 28px
  full: 9999px
  parent:
    input: 8px
    control: 10px
    card: 16px
spacing:
  xs: 4px
  sm: 8px
  md: 12px
  lg: 16px
  xl: 20px
  2xl: 28px
  outline: 2px
  gutter-mobile: 20px
  gutter-desktop: 36px
  breakpoint-wide: 900px
  touch-min: 44px
  parent-max-width: 960px
motion:
  press:
    duration: 150ms
    delay: 0ms
    timingFunction: ease
  surface-enter:
    duration: 250ms
    delay: 0ms
    timingFunction: ease-out
  stagger-step:
    duration: 250ms
    delay: 50ms
    timingFunction: ease-out
  star-reveal:
    duration: 450ms
    delay: 0ms
    timingFunction: ease-out
  star-pop:
    duration: 600ms
    delay: 0ms
    timingFunction: ease-out
  status-blink:
    duration: 1000ms
    delay: 0ms
    timingFunction: ease-in-out
  nudge:
    duration: 2400ms
    delay: 0ms
    timingFunction: ease-in-out
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    typography: "{typography.button-zh}"
    rounded: "{rounded.full}"
    height: 60px
  button-outline:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.primary}"
    typography: "{typography.section-zh}"
    rounded: "{rounded.full}"
    height: 44px
  button-celebrate:
    backgroundColor: "{colors.coral}"
    textColor: "{colors.primary}"
    typography: "{typography.button-zh}"
    rounded: "{rounded.full}"
    height: 60px
  icon-button:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.primary}"
    rounded: "{rounded.full}"
    size: 48px
  icon-button-end-call:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    rounded: "{rounded.full}"
    size: 48px
  push-to-talk:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    typography: "{typography.say-option}"
    rounded: "{rounded.full}"
    height: 56px
  push-to-talk-held:
    backgroundColor: "{colors.parent.accent}"
    textColor: "{colors.on-primary}"
  help-button:
    backgroundColor: "{colors.mist}"
    textColor: "{colors.primary}"
    typography: "{typography.label-zh}"
    rounded: "{rounded.lg}"
    height: 64px
  help-button-held:
    backgroundColor: "{colors.sun}"
  help-button-lit:
    backgroundColor: "{colors.star}"
  say-option:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.primary}"
    typography: "{typography.say-option}"
    rounded: "{rounded.lg}"
    height: 48px
    padding: 14px
  say-option-on:
    backgroundColor: "{colors.sun}"
  bubble-companion:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.primary}"
    typography: "{typography.speech}"
    rounded: "{rounded.xl}"
    padding: 16px
  bubble-child:
    backgroundColor: "{colors.sun}"
    textColor: "{colors.primary}"
    typography: "{typography.speech}"
    rounded: "{rounded.xl}"
    padding: 16px
  topic-card-hook:
    backgroundColor: "{colors.coral}"
    textColor: "{colors.primary}"
    typography: "{typography.topic-en}"
    rounded: "{rounded.2xl}"
    width: 236px
    height: 176px
    padding: 16px
  topic-card-persona:
    backgroundColor: "{colors.mint}"
    textColor: "{colors.primary}"
    rounded: "{rounded.2xl}"
  topic-card-general:
    backgroundColor: "{colors.lilac}"
    textColor: "{colors.primary}"
    rounded: "{rounded.2xl}"
  companion-stage:
    backgroundColor: "{colors.field.bengbeng}"
    textColor: "{colors.primary}"
  companion-stage-sprite:
    backgroundColor: "{colors.field.sprite}"
  companion-stage-elder:
    backgroundColor: "{colors.field.elder}"
  companion-stage-heidou:
    backgroundColor: "{colors.field.heidou}"
  companion-stage-huihui:
    backgroundColor: "{colors.field.huihui}"
  companion-stage-chunjuan:
    backgroundColor: "{colors.field.chunjuan}"
  companion-chip:
    backgroundColor: "{colors.chip.bengbeng}"
    textColor: "{colors.primary}"
    rounded: "{rounded.full}"
  companion-chip-sprite:
    backgroundColor: "{colors.chip.sprite}"
  companion-chip-elder:
    backgroundColor: "{colors.chip.elder}"
  companion-chip-heidou:
    backgroundColor: "{colors.chip.heidou}"
  companion-chip-huihui:
    backgroundColor: "{colors.chip.huihui}"
  companion-chip-chunjuan:
    backgroundColor: "{colors.chip.chunjuan}"
  hint-text:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink-mute}"
    typography: "{typography.label-zh}"
  secondary-line:
    backgroundColor: "{colors.cream}"
    textColor: "{colors.ink-soft}"
    typography: "{typography.note-zh}"
  bottom-sheet:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.primary}"
    rounded: "{rounded.sheet}"
    padding: 20px
  level-badge:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    typography: "{typography.label-zh}"
    rounded: "{rounded.sm}"
    padding: 3px
  progress-segment:
    backgroundColor: "{colors.primary}"
    rounded: "{rounded.xs}"
    height: 8px
  progress-segment-new:
    backgroundColor: "{colors.star}"
  notice-soft:
    backgroundColor: "{colors.lilac-soft}"
    textColor: "{colors.primary}"
    typography: "{typography.body-zh}"
    rounded: "{rounded.card}"
    padding: 16px
  reward-card:
    backgroundColor: "{colors.cream}"
    textColor: "{colors.primary}"
    rounded: "{rounded.card}"
    padding: 14px
  info-card:
    backgroundColor: "{colors.cloud}"
    textColor: "{colors.primary}"
    rounded: "{rounded.card}"
    padding: 16px
  friend-card:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    rounded: "{rounded.card}"
    padding: 16px
  week-block:
    backgroundColor: "{colors.sun}"
    textColor: "{colors.primary}"
    rounded: "{rounded.2xl}"
    padding: 18px
  input-login:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.primary}"
    rounded: "{rounded.lg}"
    height: 56px
    padding: 16px
  error-banner:
    backgroundColor: "{colors.error-soft}"
    textColor: "{colors.on-error-soft}"
    typography: "{typography.note-zh}"
    rounded: "{rounded.md}"
    padding: 10px
  parent-page:
    backgroundColor: "{colors.parent.background}"
    textColor: "{colors.parent.text}"
    typography: "{typography.parent-body}"
  parent-card:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.parent.text}"
    rounded: "{rounded.parent.card}"
    padding: 20px
  parent-button:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.parent.text}"
    rounded: "{rounded.parent.control}"
    padding: 8px
  parent-button-primary:
    backgroundColor: "{colors.parent.accent}"
    textColor: "{colors.on-primary}"
    rounded: "{rounded.parent.control}"
    padding: 8px
  parent-button-danger:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.parent.warn}"
    rounded: "{rounded.parent.control}"
    padding: 8px
  parent-divider:
    backgroundColor: "{colors.parent.line}"
    height: 1px
  parent-hint:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.parent.muted}"
    typography: "{typography.parent-label}"
  parent-input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.parent.text}"
    rounded: "{rounded.parent.input}"
    height: 38px
  parent-chip:
    backgroundColor: "{colors.parent.accent-soft}"
    textColor: "{colors.parent.accent}"
    typography: "{typography.parent-label}"
    rounded: "{rounded.full}"
  parent-tag:
    backgroundColor: "{colors.parent.sun-soft}"
    textColor: "{colors.parent.on-sun-soft}"
    typography: "{typography.parent-label}"
    rounded: "{rounded.full}"
  parent-stat-tile:
    backgroundColor: "{colors.parent.tile}"
    textColor: "{colors.parent.text}"
    rounded: "{rounded.md}"
    padding: 12px
---

# VocaKin design system

Live site: https://vocakin.orz.md/. The tokens above were taken from `web/src/styles.css`, `web/src/topics.ts` and `web/src/companion/registry.ts`, and checked against the deployed CSS bundle. If you change any of those values in code, change them here in the same commit.

## Overview

VocaKin is a speaking companion for kids aged about 9 to 12. A cartoon companion (BengBeng, 黑豆, 灰灰, 春卷 and others) talks with the child in English. The UI has two audiences, and each has its own style.

**Child app (login, home, call, settlement reveal, 我的).** It looks like a flat picture book (绘本平涂). The companion stands on a full-bleed block of its own pastel color. Content sits on white sheets with large rounded corners. Every edge that needs definition gets a 2px ink outline. There are no shadows, no gradients and no frosted glass. The companion is the hero of every screen, and the UI frames it. Touch targets are big because kids tap fast and often miss. The style should feel friendly, bold and calm. It must not feel like a game casino.

**Parent console (家长控制台, reports, voice settings).** It is a quiet admin UI on warm paper (`parent.background`). It uses white cards with 1px `parent.line` borders, system fonts and one teal accent. It is built for reading weekly reports and changing settings, not for delight.

Never mix the two. Child screens use `primary` ink and the picture-book tokens. Parent screens use the `parent.*` group.

## Colors

**Child app**

- **Ink (`primary`, #17233b):** All text, 2px outlines, the main dark pill buttons, level badges, filled progress segments and the dark friend card. It is the only dark color in the child app.
- **White (`surface`):** Sheets, panels, the companion's speech bubble and outline buttons.
- **Companion fields (`field.*`):** Each companion owns one pastel background: BengBeng sky blue #9fd3f0, sprite green, elder peach, 黑豆 lavender, 灰灰 straw yellow, 春卷 aqua. The stage, the reveal hero and the login stage use it through the CSS variable `--field`. `chip.*` is the lighter tint of the same hue for small surfaces. Companions not in the table fall back to BengBeng's colors. Add new companions to `COLORS` in `registry.ts`.
- **Sun (#ffd56b):** The child's own things: the child's speech bubble, a selected "可以这样说" option, a held help button, the week block and the "me" initial.
- **Star (#ffc53d):** Rewards and attention: star fills, the newest progress segment, a help button lit to nudge the child, today's week dot after the child has practiced, and the focus outline.
- **Topic colors:** coral #ff9354 is "接着上次" (hook), mint #7fd0a1 is "{伙伴} 想问你" (persona), lilac #c3b4ff is "今天的小问题" (general). Coral is also the "回首页" celebrate button on the reveal page.
- **Soft fills:** `lilac-soft` for gentle notices (time used up, rest offer), `cream` for earned stars and story cards, `mist` for idle help buttons, `cloud` for neutral info cards, and `dash` for the dashed outline of stars not yet earned.
- **Errors:** `error-soft` background with `on-error-soft` text. Do not use red text on white in the child app.
- **Muted text:** `ink-mute` for hints and secondary lines, or ink at 75% opacity on colored fields.

**Parent console**

- **Accent (`parent.accent`, #2f7d6d):** Primary buttons, the brand word, active tab underline and the "independent" skill state. `parent.accent-soft` is its chip background.
- **Warn (`parent.warn`, #b3412f):** Errors and danger buttons only.
- **Sun pair (`parent.sun-soft` + `parent.on-sun-soft`):** Tags, notes and the "prompted" state.
- **Line, tile and muted:** Borders and dividers, stat tile backgrounds, and secondary text. Put muted text on white cards (see the contrast note in Do's and Don'ts).

One shared exception: the push-to-talk button turns `parent.accent` teal while it is held. This is the only place teal appears in the child app.

## Typography

There are two families with fixed roles.

- **Bricolage Grotesque (700, 800):** Everything that is English or a display moment: the brand word, the child's name, topic titles in English, speech bubbles, "可以这样说" options, star quotes and fun-card titles. Large sizes use tight line height (0.9 to 1.05) and negative letter spacing (-0.02em to -0.045em). Only the latin subset with weights 700 and 800 is loaded through `@fontsource/bricolage-grotesque` in `main.tsx`, so Chinese characters in a display style fall back to PingFang. Do not request other weights.
- **PingFang SC stack (`--zh`):** All Chinese UI text. Buttons and headings use weight 900. Labels use 700, and hints and notes use 500. Body text is 15px at line height 1.5, and notes are 14px at 1.6.
- **Parent console:** `system-ui` with the PingFang and Microsoft YaHei fallbacks, 14 to 16px body text and 24px page titles.

The child's name on the home stage is sized by `--fit` so that long names still fit in 190px (mobile) or 320px (wide). Keep that mechanism when you edit the name.

Wide screens (900px and up) step the sizes up: the home name goes from 44px to 76px, the reveal title from 40px to 64px, the login hello from 52px to 96px, topic titles from 24px to 28px and speech bubbles from 19px to 24px.

## Layout

The layout is mobile first with one main breakpoint at **900px** (`spacing.breakpoint-wide`).

- **Under 900px:** A vertical stack. The colored companion stage fills the top (about 53 to 54svh, clamped between 320px and 470px depending on the screen), then a white sheet overlaps it by 24 to 28px with its top corners rounded. The side gutter is 20px. Topic cards scroll sideways with scroll snap.
- **900px and up:** Two columns. The stage takes the left column (`min(54.25%, 760px)`) and the content panel scrolls on the right with 30px by 36px padding. On the call screen the panel becomes a right rail `clamp(340px, 30vw, 420px)` wide. Topic cards stack vertically.
- **600 to 899px (tablet portrait, login only):** Content is centered in a column of at most 520px.
- **Short phones (height of 760px or less):** Secondary labels on the stage hide, and the companion switcher moves into a row.
- **Parent console:** A centered page of at most 960px (1040px for the parent dashboard), 20px padding and a two-column settings grid (220px intro, then the form). It collapses to one column under 720px.

Spacing mostly uses steps of 4px (4, 8, 12, 16, 20, 28), with 6, 10, 14, 18 and 22 for fine tuning inside components. Use `100svh`, not `100vh`, for full-height child screens.

## Elevation & Depth

The child app is flat. Show hierarchy with color blocks, overlap and outlines, never with shadows:

- A white sheet overlapping the colored stage is the main "layer" cue.
- 2px ink outlines separate white surfaces from white backgrounds.
- An inset ink ring (`box-shadow: inset 0 0 0 2px`) marks today's week dot. This is an outline, not a drop shadow.
- The companion3D loading glow (a radial white fade) is the only gradient, and it is a placeholder, not decoration.

The parent console uses 1px `parent.line` borders, plus a 2px `parent.accent-soft` ring for a selected persona card.

## Shapes

Shapes are soft and rounded, with no sharp corners in the child app.

- Pills (`rounded.full`) for every main action button, help chip and badge row.
- Circles for icon buttons (44 to 60px), avatar switchers, topic icons and week dots.
- 16 to 22px for cards, inputs, options and topic cards. 28px for the top of bottom sheets.
- Speech bubbles are 20px with one 6px corner that points at the speaker: bottom-left for the companion and bottom-right for the child.
- Small radii (2px and 6px) only for progress segments and the "Lv" badge.

Parent controls use 8px for inputs, 10px for buttons and 16px for cards.

## Motion & Micro-interaction

Motion is short and physical, and it exists to give feedback:

- **Press:** every tappable child element scales to 0.97 (0.94 for small round buttons, 0.96 for help buttons) on `:active`, with a 150ms transition.
- **Enter:** "可以这样说" options rise 8px and fade in over 250ms ease-out, staggered 50ms apart. Sprites fade in over 250ms when they are ready.
- **Reward:** on the reveal page each star slides in over 450ms, and a newly earned star pops (scale 0.4 to 1.15 to 1, with a rotation) over 600ms. The new progress segment flashes from faint to star yellow.
- **Status:** the call status dot blinks once per second while the companion speaks or thinks. A help button that is lit to nudge the child bounces twice over 2.4s, then stops.
- **Companion:** the speaking companion is driven by audio loudness and visemes, not by CSS loops.

Every looping or decorative animation has a `prefers-reduced-motion: reduce` override that turns it off. Add one for any new animation. Animate only `transform`, `opacity` and colors.

## Voice & Content Strategy

- **Language:** The child UI is in Simplified Chinese. English appears only as learning content (topic titles, what the companion says, suggested replies) and is always set in Bricolage Grotesque.
- **Tone:** Warm, short and spoken, like an older friend: "今天聊点什么？", "你的英文好朋友在等你", "起来动一动、喝口水吧。想接着聊也可以。" Never scold, rush or rank the child. Speaking Chinese is never punished.
- **Labels:** Short verb phrases from the child's point of view: "帮我起头", "慢一点", "说简单点", "收进趣事集", "回首页", "结束聊天".
- **Status lines:** Describe what the companion is doing: "在听你说", "在想", "在说", "正在接通".
- **Empty and error states:** Explain what will appear and how to get it, in one or two sentences: "还没有收藏的趣事卡。聊完天在结算页点「收进趣事集」就会出现在这里。" Error messages say what the child or parent can do, for example "需要麦克风才能聊天，请允许浏览器使用麦克风后再试".
- **Terminology:** 伙伴 (companion), 星星 (daily stars, 3 per day), 好友等级 / Lv (friendship level), 趣事集 (fun-card collection), 伙伴相册 (companion album), 本周 (this week). Use these exact words.
- **Parent console:** Plain and factual Chinese with short field labels. Put explanations under the control, not in the label.

## Components

The component tokens in the front matter cover fills, text, radius and size. The DESIGN.md format has no border property, so these outline rules apply on top of the tokens:

- **2px `primary` outline:** `button-outline`, `icon-button` (captions toggle, back), `say-option`, `bubble-companion`, `bubble-child`, `input-login`, the companion switcher avatars, the reveal fun card, the "me" pill and earned week badges. `help-button-lit` also gets the ink outline.
- **2px dashed outline:** stars not yet earned (`dash`), week badges not yet earned (ink at 40%), and the idle "say" hint on wide screens.
- **1px `parent.line` border:** every parent button, input and card.

Implementations:

- Home stage, name, friendship level, week dots, topic cards and actions → `@web/src/pages/Chat.tsx`
- Call screen, bubbles, "可以这样说", push-to-talk and help grid → `@web/src/pages/Chat.tsx`
- Settlement reveal, stars, friend card and fun card → `@web/src/pages/Settlement.tsx`
- Week block (shared by 我的 and the reveal page) → `@web/src/WeekBlock.tsx`
- Login stage and form → `@web/src/pages/Login.tsx`
- Companion colors and rigs → `@web/src/companion/registry.ts`
- Topic colors, icons and labels → `@web/src/topics.ts`
- Parent console → `@web/src/pages/Parent.tsx`, `@web/src/pages/ParentReport.tsx`
- All styles → `@web/src/styles.css`

Icons come from `lucide-react` at 2px stroke, inheriting `currentColor`. Topic icons are a static table in `topics.ts`, and `topics.test.ts` checks it, so register new icons there.

## Do's and Don'ts

- Do put the companion on its own `field` color and let it overflow the stage edge. The stage uses `overflow: clip`, not `hidden`.
- Do use ink pills for the one main action on a screen, and outline pills for secondary actions.
- Do keep child touch targets at 44px or larger. Main actions are 56 to 64px tall.
- Do use `sun` for things the child owns or selected, and `star` for rewards and attention.
- Do add a `prefers-reduced-motion` override with every animation.
- Don't use shadows, gradients, blur or glass on child screens.
- Don't add new hues to the child app. Pick from the field, topic and soft fills above.
- Don't use the parent teal accent in the child app, except for the held push-to-talk state.
- Don't set Chinese text in Bricolage, or English learning content in the PingFang stack.
- Don't use pure black. Ink #17233b is the darkest color.
- Don't use `dash` for anything except the dashed outline of an unearned star. It is a border color, not a fill.

**Known contrast gaps (from `npx @google/design.md lint`, 2026-12-20).** `parent.muted` text on `parent.background` is 4.49:1, and the `parent-chip` teal on `parent.accent-soft` is 4.11:1. Both are just under WCAG AA (4.5:1). New parent UI should put muted text on white cards, where it passes, and should not copy the chip pairing for body-size text. `--sun` (#f2a33a) in `styles.css` is only used by `.fun-label`, which no component renders any more, so it is left out of the tokens.