# VocaKin

给孩子用的英语口语陪练网页。伙伴像一个会说英语、有记忆的朋友，用 OpenAI Realtime 或 Gemini Live 的实时语音直接对话，孩子随时可以打断。浏览器只连我们自己的服务器，模型 API key 只存在服务端，由家长在家长页按孩子配置。

产品与技术设计见 [docs/design.md](docs/design.md)。当前完成到 S1 语音原型和 S2 账户与 key。

## 目录结构

```text
server/                     Python 3.13 服务端，uv 管理，包名 vocakin
  vocakin/
    models.py               业务数据类型（Child、Parent、Session、TranscriptLine、Persona 等）
    config.py               模型名、断句参数、时区等常量，环境变量读取
    db.py                   SQLite 业务库（标准库 sqlite3）
    security.py             密码哈希（argon2）、API key 加密（Fernet）、登录令牌
    keycheck.py             用列模型请求验证 key
    usage.py                今日剩余时长（纯函数）
    personas.py             角色注册表加载
    instructions.py         伙伴系统指令渲染 build_instructions，按钮对应的指令文本
    app.py                  FastAPI 接口与静态前端托管
    data/personas.json      6 个预设角色。加角色只改这个文件
    prompts/companion.md    伙伴系统指令模板（英文，{{变量}} 占位）
    voice/
      services.py           按厂商和对话模式构造实时语音服务
      push_to_talk.py       按住说话的用户轮次策略
      transcript.py         转写旁路：伙伴文字按播放进度放行，落库与孩子开口时长
      think.py              "等我想想"：按住期间伙伴不开口
      session.py            一次语音会话的管线、按钮消息、每日时长闸门、同一孩子只留一个会话
  tests/                    pytest，模型调用一律不联网
web/                        Vite + React + TypeScript 单页应用
  src/
    api.ts                  后端接口类型与请求封装
    avatar.ts               伙伴形象状态机 reducer（含 vitest 测试）
    Portrait.tsx            形象卡片（立绘未画，先用纯色占位）
    pages/                  登录、家长页、选伙伴、聊天页
docs/                       设计文档
```

## 本地启动

需要 [uv](https://docs.astral.sh/uv/) 和 Node.js 20 以上。

1. 配置环境变量。复制 `.env.example` 为 `.env`，填写：
   - `VOCAKIN_SECRET_KEY`：主密钥，用来加密孩子的 API key。至少 16 个字符，可用 `python -c "import secrets; print(secrets.token_urlsafe(32))"` 生成。设定后不要更换，否则已保存的 key 无法解密。
   - `VOCAKIN_ADMIN_USERNAME`、`VOCAKIN_ADMIN_PASSWORD`：首次启动时创建的家长账户。账户已存在时不会被覆盖。
   - `VOCAKIN_DATA_DIR`：业务库目录，留空则用仓库根目录下的 `data/`。

   模型 API key 不放在 `.env` 里，由家长登录后在家长页为每个孩子填写。

2. 构建前端：

   ```bash
   cd web
   npm install
   npm run build
   ```

3. 启动服务端（会托管 `web/dist`）：

   ```bash
   cd server
   uv sync
   uv run python -m vocakin --port 7860
   ```

   浏览器打开 <http://127.0.0.1:7860>，用家长账户登录，新建孩子账户并填写 key，再用孩子账户登录选伙伴、开始聊天。

开发前端时可以另开一个终端运行 `npm run dev`，Vite 会把 `/api` 转发到 7860 端口。

麦克风需要安全上下文：本机用 `127.0.0.1` 或 `localhost` 访问即可，部署到服务器后必须走 HTTPS。

## 测试

```bash
cd server && uv run pytest
cd web && npm test && npm run build
```

### 语音探针

`server/tools/voice_probe.py` 不开浏览器，用 aiortc 模拟孩子和伙伴实时对话，测抢话、回复延迟、打断和转写落库。它会读仓库根 `.env` 的 `OPENAI_API_KEY`，用这个 key 调 OpenAI TTS 生成孩子说的话，再经家长接口写给测试孩子。然后在 `--work-dir` 下用测试主密钥和测试账号起一个本地服务端，跑完自动关闭。每次会话都会真实调用 OpenAI，会产生费用。

```bash
cd server
uv run python tools/voice_probe.py --work-dir <仓库外的临时目录> \
  --scenario pause --scenario plain --scenario barge --runs 2
uv run python tools/voice_probe.py --work-dir <同上> --scenario plain --turn-mode push_to_talk
uv run python tools/voice_probe.py --work-dir <同上> --scenario greet --persona luna
```

场景有六个：
- `pause`：孩子说半句，停 2.5 秒，再说后半句。
- `plain`：孩子说一句完整的话。
- `barge`：伙伴开场白开口 0.5 秒后，孩子说 "Wait, wait!"。
- `barge_mid`：孩子问伙伴一个问题，伙伴回答到 1.5 秒时孩子说 "Wait, wait!"。
- `hold`：按住"等我想想"，孩子说一句完整的话，停 5 秒再续一句，然后松开。
- `greet`：只收开场白，用来检查角色音色能否建会话。

每次会话在 `<work-dir>/runs/` 下写 `metrics.json`、RTVI 事件时间线和伙伴录音，汇总追加到 `<work-dir>/results.jsonl`，终端打印一行中文摘要。服务端日志在 `<work-dir>/server.log`。

摘要里的质量指标：
- 回复句数、打断后是否重说：按模型想说的全文（RTVI 的 bot-llm-text）统计，不受打断截短影响。
- 多记：一行伙伴落库文字的字符数乘 40 毫秒，超过它之前客户端实际收到的有声时长，就算记下了没播出的话。
- 按住期间伙伴是否出声：以客户端收到的音频音量为准，另报按住期间模型是否开始过生成。

`--reanalyze <runs 目录>` 用已有的 `events.json` 和 `metrics.json` 离线重算这些指标，不联网。

## 基座与致谢

- [pipecat](https://github.com/pipecat-ai/pipecat)（BSD 2-Clause License，Copyright (c) 2024–2026, Daily）：语音管线、SmallWebRTC 传输、OpenAI Realtime 与 Gemini Live 服务。以依赖方式使用 `pipecat-ai==1.17.0`。
- [pipecat-examples](https://github.com/pipecat-ai/pipecat-examples)（BSD 2-Clause License，Copyright (c) 2024–2025, Daily）：`server/vocakin/voice/push_to_talk.py` 改写自其中的 push-to-talk 示例，`/api/offer` 的写法参考 p2p-webrtc 示例。
- [pipecat-client-web](https://github.com/pipecat-ai/pipecat-client-web)（BSD 2-Clause License）：前端的 `@pipecat-ai/client-js`、`@pipecat-ai/client-react`、`@pipecat-ai/small-webrtc-transport`。
- [mem0](https://github.com/mem0ai/mem0)（Apache License 2.0）：计划在 S4 接入，作为伙伴的记忆层。
- [Lucide](https://lucide.dev)（ISC License）：界面图标，使用 `lucide-react`。

以上项目的许可证要求保留版权声明。分发本项目时请一并保留各依赖包内附带的 LICENSE 文件。
