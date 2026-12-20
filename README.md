# VocaKin

给孩子用的英语口语陪练网页。伙伴像一个会说英语、有记忆的朋友，用 OpenAI Realtime 或 Gemini Live 的实时语音直接对话，孩子随时可以打断。浏览器只连我们自己的服务器，模型 API key 只存在服务端，由家长在家长页按孩子配置。

产品与技术设计见 [docs/design.md](docs/design.md)。界面视觉规范（颜色、字体、圆角、动效、组件 token）见根目录 [DESIGN.md](DESIGN.md)，改界面前先读，改了样式同步更新它。当前完成到 S1 语音原型和 S2 账户与 key。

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

## 语音线路

浏览器先用 WebRTC（SmallWebRTC，`/api/offer`）直连服务器。从发出 offer 起 5 秒内没连上，就自动改走 WebSocket 备用线路（`/api/ws`，音频和 RTVI 消息都走这条连接）。聊天时页面上会显示「语音线路：直连」或「语音线路：备用」。两条线路共用同一套会话逻辑：鉴权、预检、同一孩子只留一个会话、每日时长、转写、按钮。

- WebRTC 只用 `VOCAKIN_RTC_PORT_MIN` 到 `VOCAKIN_RTC_PORT_MAX` 的 UDP 端口（默认 40000-40100），服务器防火墙要放行这段端口。
- 服务器网卡只有内网地址时，设置 `VOCAKIN_PUBLIC_IP`，应答里的候选地址会改成公网 IP。
- 备用线路在浏览器端用 `@pipecat-ai/websocket-transport`，只在直连失败时才加载。

## 部署

目标是阿里云韩国轻量服务器（43.108.20.246），域名 `vocakin.orz.md`（Cloudflare 灰云直连）。宿主机 nginx 已经承载其他站点，证书由宿主机 certbot 管理。应用跑在 Docker 容器里，部署文件都在 `deploy/`：

```text
deploy/
  Dockerfile                        多阶段：Node 构建前端，Python 3.13 slim + uv 装依赖，非 root 运行
  Dockerfile.dockerignore           构建上下文排除项（不带 .env、data、node_modules）
  docker-compose.yml                host 网络，只监听 127.0.0.1:8770；内存上限 700m；健康检查 /api/health
  nginx/vocakin.orz.md.bootstrap.conf  首次签证书用，只开 80
  nginx/vocakin.orz.md.conf         正式配置：80 跳 443，反代 HTTP 和 WebSocket
  deploy.sh                         在本机运行，经 ssh 部署
```

### 部署前需要做的事

1. 本机能 `ssh root@43.108.20.246` 免密登录。
2. 在阿里云轻量服务器控制台的防火墙放行 **UDP 40000-40100**（WebRTC 直连用）。不放行也能用，浏览器会自动改走备用线路，只是延迟和抗丢包不如直连。
3. DNS：`vocakin.orz.md` 的 A 记录指向 43.108.20.246，Cloudflare 设为仅 DNS（灰云）。

### 运行

```bash
deploy/deploy.sh --dry-run   # 只打印步骤和服务器上要跑的脚本，不连服务器
deploy/deploy.sh             # 部署当前提交（HEAD）
```

脚本依次做这些事，任何一步失败立即停止：

1. 检查服务器有 docker、docker compose、nginx、certbot、curl；现有 nginx 配置能通过 `nginx -t`；nginx 会加载 `/etc/nginx/conf.d/*.conf`；没有别的文件已经声明 `vocakin.orz.md`。
2. 用 `git archive HEAD` 把代码同步到 `/opt/vocakin/app`，上一版留在 `app.prev`。
3. 服务器上没有 `/opt/vocakin/.env` 时，本机生成随机主密钥，提示输入家长管理员用户名和密码，经 ssh 标准输入写进去（权限 600）。已存在就不动。OpenAI key 不从本机复制，由家长登录后在家长页填写。
4. 在服务器上构建镜像，`docker compose up -d`，等 `/api/health` 返回 200。
5. 没有证书时先放引导版 nginx 配置，用 `certbot certonly --webroot` 签发（不改 nginx 配置文件，续期后自动 reload nginx）。
6. 放正式 nginx 配置。只写 `/etc/nginx/conf.d/vocakin.orz.md.conf` 这一个文件，`nginx -t` 不通过就恢复原样并停止，不碰其他站点的配置。
7. 从本机请求 `https://vocakin.orz.md/api/health`。

重复运行结果一致：代码和镜像更新为当前提交，`.env` 和证书保留，nginx 配置没变化时不 reload。

### 注意

- 服务器可用内存约 460MB。实测容器空闲时进程常驻约 166MB，一场会话峰值约 230MB，结束后稳定在约 200MB，第二场不再增长。
- 在服务器上构建镜像时 `npm ci` 和前端构建会临时占用几百 MB 内存，可能挤到同机其他站点。如果构建被系统杀掉，可以在本机构建后传过去：`docker build -f deploy/Dockerfile -t vocakin:latest . && docker save vocakin:latest | gzip | ssh root@43.108.20.246 'gunzip | docker load'`，再在服务器上 `cd /opt/vocakin/app && VOCAKIN_HOME=/opt/vocakin docker compose -f deploy/docker-compose.yml up -d`（不加 `--build`）。镜像约 2GB。
- 业务库在服务器的 `/opt/vocakin/data/vocakin.db`，备份复制这个文件即可。
- 查看日志：`cd /opt/vocakin/app && VOCAKIN_HOME=/opt/vocakin docker compose -f deploy/docker-compose.yml logs -f`。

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
uv run python tools/voice_probe.py --work-dir <同上> --scenario plain --transport ws   # 走 WebSocket 备用线路
```

`--transport ws` 时孩子音频按浏览器端的 16k protobuf 帧发给 `/api/ws`，伙伴音频以到达时刻计时（没有浏览器的播放缓冲）。在 worktree 里运行时用 `--env-file` 指向放 key 的 `.env`。探针自己起服务端时会打印服务端进程树的内存：会话前、会话中峰值、结束 3 秒后。

`--eagerness low|medium|high|auto` 用指定的 OpenAI 断句档位起服务端（经环境变量 `VOCAKIN_OPENAI_VAD_EAGERNESS` 传入，不改 `config.py` 的默认值），不能和 `--base-url` 一起用。

主要场景：
- `pause`：孩子说半句，停 2.5 秒，再说后半句。
- `plain`：孩子说一句完整的话。
- `barge`：伙伴开场白开口 0.5 秒后，孩子说 "Wait, wait!"。
- `barge_mid`：孩子问伙伴一个问题，伙伴回答到 1.5 秒时孩子说 "Wait, wait!"。
- `hold`：按住"等我想想"，孩子说一句完整的话，停 5 秒再续一句，然后松开。
- `greet`：只收开场白，用来检查角色音色能否建会话。
- `k_*`：孩子式的说完的话，每句一场会话，开场白后说一句再等回复。`k_pizza`、`k_yes`、`k_cat` 是很短的答句，`k_um_cats`、`k_um_school` 带 um 和句中停顿，`k_park` 是中式语法。摘要里会报断句时刻（伙伴开口前最后一次 user-stopped-speaking）、开始生成时刻、服务端 ttfb、句中最长停顿、是否句中抢话，以及孩子说完 12 秒内伙伴没开口的"无回应"。回复最多等 20 秒。

每次会话在 `<work-dir>/runs/` 下写 `metrics.json`、RTVI 事件时间线和伙伴录音，汇总追加到 `<work-dir>/results.jsonl`，终端打印一行中文摘要。服务端日志在 `<work-dir>/server.log`。

摘要里的质量指标：
- 回复句数、打断后是否重说：按模型想说的全文（RTVI 的 bot-llm-text）统计，不受打断截短影响。
- 多记：一行伙伴落库文字的字符数乘 40 毫秒，超过它之前客户端实际收到的有声时长，就算记下了没播出的话。
- 按住期间伙伴是否出声：以客户端收到的音频音量为准，另报按住期间模型是否开始过生成。

`--reanalyze <runs 目录>` 用已有的 `events.json` 和 `metrics.json` 离线重算这些指标，不联网。

### 教学评测

`server/tools/teaching_eval.py` 复用语音探针的零件，按等级让模拟孩子和真实的实时模型聊一场，用代码算伙伴的教学行为（设计见 [docs/pedagogy.md](docs/pedagogy.md) 第 4 节）。每个等级一套固定台词：L1 只答单词、夹一句中文；L2 是带典型错误的简单句；L3 是带一处错误的小叙述。每场用全新的数据目录，家长先设好等级，会后等分析出结果（会后分析只走 OpenAI，豆包线路不等）。默认走 OpenAI 实时；`--provider doubao` 或 `seed` 走豆包两条线路，用 `.env` 里的火山 key，孩子录音在 `<work-dir>/audio` 已有时不需要 OpenAI。`--server-dir <旧提交的 git worktree>/server` 用另一份代码起服务端，同一线路上跑基线对比。

```bash
cd server
uv run python tools/teaching_eval.py --work-dir <仓库外的临时目录> --label baseline --runs 3
uv run python tools/teaching_eval.py --work-dir <同上> --level L2 --runs 1
uv run python tools/teaching_eval.py --summarize <同上>   # 只重新汇总，不联网
```

伙伴是"文本模型 + 指令"的线路（豆包三段式）可以只测文字：`server/tools/teaching_text_eval.py` 把同一套台词当文字发给方舟 doubao-seed-2-0-mini 或 DeepSeek，几分钟跑几十场，没有识别丢字，适合比较指令改动。测不了 OpenAI 实时和豆包实时这两种语音到语音的模型，结论要在那两条线路上再确认。

```bash
uv run python tools/teaching_text_eval.py --model ark --runs 20 --out <结果.json>
uv run python tools/teaching_text_eval.py --model deepseek --server-dir <旧提交 worktree>/server --out <基线.json>
uv run python tools/teaching_text_eval.py --summarize <结果.json>
```

`--child sim` 换成会接话的模拟孩子：孩子由另一家模型扮演（`--child-model`，默认和伙伴不同家），只看到等级人设和对话，每轮卡住、说中文、犯语法错由代码按场次掷骰子，新旧指令两组遇到的骰子一样（`server/tools/sim_child.py`）。当天目标固定为句型显眼的 L1-04、L2-08、L3-04，汇总伙伴给机会的问句、用目标句型说自己的事、给句头，孩子用上句型，以及孩子卡住后是否退到二选一。

```bash
uv run python tools/teaching_text_eval.py --model ark --child sim --runs 40 --out <结果.json>
```

加 `--coach` 时，伙伴每次回复前按 `vocakin/learning/coach.py` 附逐轮提示（只跟这一次请求，不进对话记录，和线上接线后的做法一样），汇总多出示范提示和句头提示的照做次数、提示那条回复的词数、把提示念出来的泄漏次数和跟读式说法次数。

固定台词模式按等级汇总：伙伴每条回复的词数和句数、每条几个问句、问句类型（二选一、yes/no、wh、tell me、why/how、请孩子跟说）、We say 次数和是否连着两条、对台词里每处错误是 We say、顺带重述还是没管、伙伴说话占全部英文词的比例、超过本级句长上限（`levels.json` 的 `max_words`，不算 We say 那句）的句子占比，以及会后分析判定的当天目标结果（这一项由分析模型判，其余由代码算）。每场的对话和指标在 `<work-dir>/<等级>_<序号>/result.json`，汇总在 `summary.json`。孩子说的话按台词顺序和伙伴的回复对齐，转写把一句拆成两行时已并回一轮；豆包线路偶尔整句识别不出（多是 "Yes." 这类单词），伙伴不回话，评测记一次漏接接着往下说，那一场后面的对齐会错一位。

## 基座与致谢

- [pipecat](https://github.com/pipecat-ai/pipecat)（BSD 2-Clause License，Copyright (c) 2024–2026, Daily）：语音管线、SmallWebRTC 传输、OpenAI Realtime 与 Gemini Live 服务。以依赖方式使用 `pipecat-ai==1.17.0`。
- [pipecat-examples](https://github.com/pipecat-ai/pipecat-examples)（BSD 2-Clause License，Copyright (c) 2024–2025, Daily）：`server/vocakin/voice/push_to_talk.py` 改写自其中的 push-to-talk 示例，`/api/offer` 的写法参考 p2p-webrtc 示例。
- [pipecat-client-web](https://github.com/pipecat-ai/pipecat-client-web)（BSD 2-Clause License）：前端的 `@pipecat-ai/client-js`、`@pipecat-ai/client-react`、`@pipecat-ai/small-webrtc-transport`。
- [mem0](https://github.com/mem0ai/mem0)（Apache License 2.0）：计划在 S4 接入，作为伙伴的记忆层。
- [Lucide](https://lucide.dev)（ISC License）：界面图标，使用 `lucide-react`。

以上项目的许可证要求保留版权声明。分发本项目时请一并保留各依赖包内附带的 LICENSE 文件。
