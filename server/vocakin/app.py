"""FastAPI 应用：登录、家长接口、孩子接口、静态前端。"""

import time
from collections import deque
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import urlsplit

from cryptography.fernet import InvalidToken
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response, WebSocket
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pipecat.transports.smallwebrtc.request_handler import (
    SmallWebRTCPatchRequest,
    SmallWebRTCRequest,
    SmallWebRTCRequestHandler,
)
from pydantic import BaseModel, Field
from starlette.websockets import WebSocketDisconnect
from starlette.requests import HTTPConnection

from . import config
from .db import Database, now_utc
from .instructions import build_instructions, opening_message, tells_story
from .keycheck import check_key
from .learning import LearningLoop
from .learning.progress import load_micro_skills
from .learning_api import learning_router
from .usage import in_quiet_hours, quiet_reason, remaining_seconds_today, seconds_until_quiet, start_of_day
from .voice.rtc_network import announce_public_ip, limit_ice_ports
from .voice.services import Credentials
from .voice.session import (
    PROVIDER_NAMES,
    OneSessionPerChild,
    SessionHandle,
    SessionPlan,
    run_session,
    webrtc_transport,
    websocket_transport,
)
from .models import (
    MAX_CALL_NAME,
    Child,
    Level,
    LevelSource,
    Parent,
    Persona,
    Provider,
    RealtimeTier,
    Role,
    SessionBrief,
    TopicCard,
    TopicKind,
    TurnMode,
    clean_call_name,
)
from .personas import personas
from .voices import default_voice, is_voice, voice_for, voice_options
from .topics import find_topic, todays_topics
from .security import (
    KeyCipher,
    hash_password,
    hash_session_token,
    mask_key,
    new_session_token,
    verify_password,
)


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


# 孩子密码由家长设，发起人要用 4 位数字方便孩子记；家长密码仍至少 6 位
CHILD_PASSWORD_MIN = 4
PARENT_PASSWORD_MIN = 6


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=PARENT_PASSWORD_MIN, max_length=256)


class ChildCreate(BaseModel):
    nickname: str = Field(min_length=1, max_length=32)
    grade: str = Field(min_length=1, max_length=16)
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=CHILD_PASSWORD_MIN, max_length=256)
    level: Level | None = None  # 不填就在第一次聊天时定级
    daily_minutes_limit: int = Field(default=config.DEFAULT_DAILY_MINUTES, ge=1, le=240)
    turn_mode: TurnMode = "natural"
    quiet_on: bool = True


HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"


class ChildUpdate(BaseModel):
    nickname: str | None = Field(default=None, min_length=1, max_length=32)
    grade: str | None = Field(default=None, min_length=1, max_length=16)
    username: str | None = Field(default=None, min_length=3, max_length=64)
    password: str | None = Field(default=None, min_length=CHILD_PASSWORD_MIN, max_length=256)
    level: Level | None = None
    daily_minutes_limit: int | None = Field(default=None, ge=1, le=240)
    turn_mode: TurnMode | None = None
    call_name: str | None = Field(default=None, max_length=MAX_CALL_NAME)  # 空字符串：清掉，伙伴下次重新问
    quiet_on: bool | None = None
    quiet_start: str | None = Field(default=None, pattern=HHMM)
    quiet_end: str | None = Field(default=None, pattern=HHMM)
    provider: Provider | None = None  # 切线路；OpenAI、Gemini 要先存过这家的 key，豆包实时用服务器的 key
    realtime_tier: RealtimeTier | None = None


# 家长自己填 key 的线路
KeyProvider = Literal["openai", "gemini"]


class KeyBody(BaseModel):
    provider: KeyProvider
    api_key: str = Field(min_length=8, max_length=512)


class PersonaChoice(BaseModel):
    persona_id: str
    persona_name: str | None = Field(default=None, max_length=32)  # 不填就用孩子以前给它起的名字或默认名


class VoiceChoice(BaseModel):
    voice: str = Field(min_length=1, max_length=32)


class ChildView(BaseModel):
    """接口返回的孩子信息，不含密码哈希和 key 密文。"""

    id: int
    nickname: str
    grade: str
    username: str
    level: Level
    level_source: LevelSource
    persona_id: str | None
    persona_name: str | None
    provider: Provider
    api_key_last4: str | None
    api_key_provider: Provider | None
    realtime_tier: RealtimeTier
    available_providers: list[Provider]  # 家长页能选的线路；豆包实时要服务器配了火山 key 才出现
    daily_minutes_limit: int
    turn_mode: TurnMode
    call_name: str | None
    quiet_on: bool
    quiet_start: str
    quiet_end: str


class PersonaView(BaseModel):
    id: str
    default_name: str
    intro_line: str
    suitable_levels: list[Level]


class VoiceOptionView(BaseModel):
    id: str
    label: str


class CompanionVoiceView(BaseModel):
    persona_id: str
    name: str
    default_voice: str
    voice: str


class VoicesView(BaseModel):
    """家长页「伙伴声音」：孩子当前线路可选的音色，以及每个伙伴正在用的音色。"""

    provider: Provider
    options: list[VoiceOptionView]
    companions: list[CompanionVoiceView]


class TopicView(BaseModel):
    """首页话题卡。开场说明不下发：开聊只传卡 id，说明永远由服务端按 id 取。"""

    id: str
    kind: TopicKind
    icon: str
    title_zh: str
    title_en: str


def topic_view(card: TopicCard) -> TopicView:
    return TopicView(id=card.id, kind=card.kind, icon=card.icon, title_zh=card.title_zh, title_en=card.title_en)


def persona_view(p: Persona) -> PersonaView:
    return PersonaView(id=p.id, default_name=p.default_name, intro_line=p.intro_line,
                       suitable_levels=list(p.suitable_levels))


def create_app(settings: config.Settings, *, learning: LearningLoop | None = None,
               clock: Callable[[], datetime] = now_utc) -> FastAPI:
    """clock 是深夜时段和每日时长判断用的时钟，测试替身的接缝。"""
    db = Database(settings.db_path)
    db.close_dangling_sessions()
    cipher = KeyCipher(settings.secret_key)
    learning = learning or LearningLoop(db, cipher, settings.data_dir)
    if settings.admin_username and settings.admin_password:
        if not db.get_parent_by_username(settings.admin_username):
            db.ensure_parent(settings.admin_username, hash_password(settings.admin_password))

    limit_ice_ports(settings.rtc_port_min, settings.rtc_port_max)
    webrtc = SmallWebRTCRequestHandler()
    pc_owners: dict[str, int] = {}
    live_sessions = OneSessionPerChild(on_release=learning.wake)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await learning.start()
        yield
        await learning.stop()
        await webrtc.close()

    app = FastAPI(title="VocaKin", lifespan=lifespan)
    app.state.db = db
    app.state.cipher = cipher
    app.state.settings = settings
    app.state.learning = learning

    def key_last4(child: Child) -> str | None:
        # 主密钥换过就解不开，按"未配置"显示，让家长能重新填写
        if not child.api_key_encrypted:
            return None
        try:
            return mask_key(cipher.decrypt(child.api_key_encrypted))
        except InvalidToken:
            return None

    def available_providers() -> list[Provider]:
        return ["openai", "gemini", *(["seed"] if config.doubao_keys() else [])]

    def child_view(child: Child) -> ChildView:
        last4 = key_last4(child)
        # 选过的角色下线了，就当作还没选，前端会带孩子重新选一个
        chosen = child.persona_id in personas()
        return ChildView(
            id=child.id, nickname=child.nickname, grade=child.grade, username=child.username,
            level=child.level, level_source=child.level_source,
            persona_id=child.persona_id if chosen else None, persona_name=child.persona_name if chosen else None,
            provider=child.provider, api_key_last4=last4, api_key_provider=child.api_key_provider,
            realtime_tier=child.realtime_tier, available_providers=available_providers(),
            daily_minutes_limit=child.daily_minutes_limit, turn_mode=child.turn_mode, call_name=child.call_name,
            quiet_on=bool(child.quiet_on), quiet_start=child.quiet_start, quiet_end=child.quiet_end,
        )

    def current_identity(request: HTTPConnection) -> tuple[Role, int]:
        token = request.cookies.get(config.SESSION_COOKIE)
        found = db.lookup_token(hash_session_token(token)) if token else None
        if not found:
            raise HTTPException(401, "请先登录")
        return found

    def require_parent(identity: Annotated[tuple[Role, int], Depends(current_identity)]) -> Parent:
        role, user_id = identity
        parent = db.get_parent(user_id) if role == "parent" else None
        if not parent:
            raise HTTPException(403, "只有家长可以访问")
        return parent

    def require_child(identity: Annotated[tuple[Role, int], Depends(current_identity)]) -> Child:
        role, user_id = identity
        child = db.get_child(user_id) if role == "child" else None
        if not child:
            raise HTTPException(403, "只有孩子账户可以访问")
        return child

    def owned_child(child_id: int, parent: Annotated[Parent, Depends(require_parent)]) -> Child:
        child = db.get_child_of_parent(parent.id, child_id)
        if not child:
            raise HTTPException(404, "找不到这个孩子账户")
        return child

    @app.get("/api/health")
    def health() -> dict:
        return {"ok": True}

    # 登录

    # 孩子密码只有 4 位数字，一万种组合，不限次数几分钟就能试出来。按账号名记最近的失败时刻，
    # 窗口内错满次数就先拒绝，不再验密码。单进程部署，放内存里就够
    failures: dict[str, deque[float]] = {}

    @app.post("/api/login")
    def login(body: LoginBody, response: Response) -> dict:
        key = body.username.strip().lower()
        recent = failures.setdefault(key, deque())
        now = time.monotonic()
        while recent and now - recent[0] > config.LOGIN_LOCK_SECONDS:
            recent.popleft()
        if len(recent) >= config.LOGIN_MAX_FAILURES:
            raise HTTPException(429, f"密码试错太多次了，请 {config.LOGIN_LOCK_SECONDS // 60} 分钟后再试")
        parent = db.get_parent_by_username(body.username)
        child = None if parent else db.get_child_by_username(body.username)
        user = parent or child
        if not user or not verify_password(user.password_hash, body.password):
            recent.append(now)
            raise HTTPException(401, "用户名或密码不对")
        failures.pop(key, None)
        role: Role = "parent" if parent else "child"
        token = new_session_token()
        ttl = timedelta(days=config.SESSION_TTL_DAYS)
        db.save_token(hash_session_token(token), role, user.id, ttl)
        response.set_cookie(
            config.SESSION_COOKIE, token, max_age=int(ttl.total_seconds()), httponly=True,
            samesite="lax", secure=settings.cookie_secure,
        )
        return {"role": role}

    @app.post("/api/logout")
    def logout(request: Request, response: Response) -> dict:
        token = request.cookies.get(config.SESSION_COOKIE)
        if token:
            db.delete_token(hash_session_token(token))
        response.delete_cookie(config.SESSION_COOKIE)
        return {"ok": True}

    @app.get("/api/me")
    def me(identity: Annotated[tuple[Role, int], Depends(current_identity)]) -> dict:
        role, user_id = identity
        if role == "parent":
            parent = db.get_parent(user_id)
            if not parent:
                raise HTTPException(401, "请先登录")
            return {"role": "parent", "username": parent.username}
        child = db.get_child(user_id)
        if not child:
            raise HTTPException(401, "请先登录")
        return {"role": "child", "child": child_view(child)}

    @app.post("/api/me/password")
    def change_my_password(body: PasswordChange, parent: Annotated[Parent, Depends(require_parent)]) -> dict:
        if not verify_password(parent.password_hash, body.current_password):
            raise HTTPException(400, "当前密码不对")
        db.set_parent_password(parent.id, hash_password(body.new_password))
        return {"ok": True}

    # 家长

    @app.get("/api/children")
    def list_children(parent: Annotated[Parent, Depends(require_parent)]) -> list[ChildView]:
        return [child_view(c) for c in db.list_children(parent.id)]

    @app.post("/api/children", status_code=201)
    def create_child(body: ChildCreate, parent: Annotated[Parent, Depends(require_parent)]) -> ChildView:
        try:
            child = db.create_child(
                parent.id, nickname=body.nickname, grade=body.grade, username=body.username,
                password_hash=hash_password(body.password), level=body.level or "L1",
                daily_minutes_limit=body.daily_minutes_limit, turn_mode=body.turn_mode,
                level_source="parent" if body.level else "default", quiet_on=body.quiet_on,
            )
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        return child_view(child)

    @app.patch("/api/children/{child_id}")
    def update_child(body: ChildUpdate, child: Annotated[Child, Depends(owned_child)]) -> ChildView:
        changes = body.model_dump(exclude_none=True)
        new_provider = changes.get("provider")
        if new_provider and new_provider != child.provider:
            # 豆包三段式原型不列在家长页，只给本机实测用接口切
            if new_provider not in [*available_providers(), *(["doubao"] if config.doubao_keys() else [])]:
                raise HTTPException(400, "这条线路现在不能选")
            if new_provider in ("openai", "gemini") and child.api_key_provider != new_provider:
                raise HTTPException(400, f"先在下面保存 {PROVIDER_NAMES[new_provider]} 的 API key，保存 key 时会一起切过去")
        if "password" in changes:
            changes["password_hash"] = hash_password(changes.pop("password"))
        if "level" in changes:
            changes["level_source"] = "parent"
        if "call_name" in changes:
            raw = changes["call_name"]
            changes["call_name"] = clean_call_name(raw)
            if raw.strip() and changes["call_name"] is None:
                raise HTTPException(400, "称呼只能是名字（字母或汉字），不超过 32 个字")
        if changes.get("quiet_start", child.quiet_start) == changes.get("quiet_end", child.quiet_end):
            raise HTTPException(400, "深夜时段的开始和结束时间不能一样")
        try:
            return child_view(db.update_child(child.id, **changes))
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @app.put("/api/children/{child_id}/key")
    def save_key(body: KeyBody, child: Annotated[Child, Depends(owned_child)]) -> ChildView:
        encrypted = cipher.encrypt(body.api_key.strip())
        return child_view(db.update_child(child.id, provider=body.provider, api_key_encrypted=encrypted,
                                          api_key_provider=body.provider))

    @app.post("/api/children/{child_id}/key/test")
    async def test_key(child: Annotated[Child, Depends(owned_child)]) -> dict:
        if not child.api_key_encrypted or child.api_key_provider not in ("openai", "gemini"):
            raise HTTPException(400, "还没有保存 API key")
        result = await check_key(child.api_key_provider, cipher.decrypt(child.api_key_encrypted))
        return {"ok": result.ok, "message": result.message}

    def voices_view(child: Child) -> VoicesView:
        overrides = db.companion_voices(child.id, child.provider)
        names = db.companion_names(child.id)
        return VoicesView(
            provider=child.provider,
            options=[VoiceOptionView(id=v.id, label=v.label) for v in voice_options()[child.provider]],
            companions=[
                CompanionVoiceView(persona_id=p.id, name=names.get(p.id) or p.default_name,
                                   default_voice=default_voice(p, child.provider),
                                   voice=voice_for(p, child.provider, overrides))
                for p in personas().values()
            ],
        )

    @app.get("/api/children/{child_id}/voices")
    def companion_voices(child: Annotated[Child, Depends(owned_child)]) -> VoicesView:
        return voices_view(child)

    @app.put("/api/children/{child_id}/voices/{persona_id}")
    def choose_voice(persona_id: str, body: VoiceChoice, child: Annotated[Child, Depends(owned_child)]) -> VoicesView:
        persona = personas().get(persona_id)
        if not persona:
            raise HTTPException(400, "没有这个伙伴")
        if not is_voice(child.provider, body.voice):
            raise HTTPException(400, "这条线路没有这个音色")
        chosen = None if body.voice == default_voice(persona, child.provider) else body.voice
        db.set_companion_voice(child.id, persona.id, child.provider, chosen)
        return voices_view(child)

    # 孩子

    @app.get("/api/personas")
    def list_personas(_: Annotated[Child, Depends(require_child)]) -> list[PersonaView]:
        return [persona_view(p) for p in personas().values()]

    @app.post("/api/me/persona")
    def choose_persona(body: PersonaChoice, child: Annotated[Child, Depends(require_child)]) -> ChildView:
        persona = personas().get(body.persona_id)
        if not persona:
            raise HTTPException(400, "没有这个伙伴")
        name = ((body.persona_name or "").strip() or db.companion_names(child.id).get(body.persona_id)
                or persona.default_name)
        return child_view(db.choose_persona(child.id, body.persona_id, name))

    @app.get("/api/me/topics")
    def my_topics(child: Annotated[Child, Depends(require_child)]) -> list[TopicView]:
        if child.persona_id not in personas():
            return []
        cards = todays_topics(child, learning.outline(child), learning.today())
        return [topic_view(c) for c in cards]

    app.include_router(learning_router(learning, require_child, owned_child))

    # 语音会话

    def remaining_seconds(child: Child, now: datetime) -> int:
        since = start_of_day(now, config.CHILD_TIMEZONE)
        return remaining_seconds_today(db.sessions_since(child.id, since), child.daily_minutes_limit,
                                       now, config.CHILD_TIMEZONE)

    def check_can_start(child: Child) -> tuple[Persona, Credentials, int]:
        """开会话前的全部检查，失败时给孩子看得懂的中文原因。不碰 mem0，不发网络请求。"""
        persona = personas().get(child.persona_id or "")
        if not persona:
            raise HTTPException(409, "还没有选伙伴，先去选一个吧")
        # 豆包两条线路用服务端环境变量里的 key，孩子档案里不用有 key
        server_keys = child.provider in ("doubao", "seed")
        if not server_keys and not child.api_key_encrypted:
            raise HTTPException(409, "家长还没有给你配置 API key，请让家长在家长页填写后再来")
        now, tz, quiet = clock(), config.CHILD_TIMEZONE, child.quiet_hours
        if quiet and in_quiet_hours(quiet, now, tz):
            raise HTTPException(403, quiet_reason(quiet, now, tz, child.persona_name or persona.default_name))
        left = remaining_seconds(child, now)
        if left <= 0:
            raise HTTPException(429, "今天的练习时间已经用完啦，明天再来吧")
        # 聊到深夜时段开始也按到点收尾
        if quiet:
            left = min(left, seconds_until_quiet(quiet, now, tz))
        if child.provider == "seed" and child.turn_mode != "natural":
            raise HTTPException(409, "豆包实时线路暂时只支持自然对话，请让家长在家长页改成自然对话")
        if server_keys:
            keys = config.doubao_keys()
            if not keys:
                raise HTTPException(409, "服务端没有配置豆包的 key")
            return persona, keys, left
        try:
            api_key = cipher.decrypt(child.api_key_encrypted)
        except InvalidToken as e:
            raise HTTPException(409, "保存的 API key 无法解密，请让家长重新填写") from e
        return persona, api_key, left

    def plan_session(child: Child, brief: SessionBrief, topic_id: str | None) -> SessionPlan:
        persona, credentials, left = check_can_start(child)
        # 断线续聊时接着刚才的话说，点的卡不算数；认不出的卡 id 按随便聊处理
        if not brief.resume:
            brief = replace(brief, topic=find_topic(child, brief, topic_id))
        voice = voice_for(persona, child.provider, db.companion_voices(child.id, child.provider))
        return SessionPlan(
            child_id=child.id, persona_id=persona.id, provider=child.provider, credentials=credentials,
            instructions=build_instructions(child, persona, brief, load_micro_skills()),
            voice=voice, turn_mode=child.turn_mode, remaining_seconds=left,
            goal=brief.goal, opening=opening_message(brief, child),
            story_level=brief.story.level if tells_story(brief, child) else None,
            realtime_tier=child.realtime_tier,
        )

    @app.get("/api/session/preflight")
    def preflight(child: Annotated[Child, Depends(require_child)]) -> dict:
        _, _, left = check_can_start(child)
        return {"ok": True, "remaining_seconds": left}

    @app.get("/api/me/usage")
    def usage(child: Annotated[Child, Depends(require_child)]) -> dict:
        return {"remaining_seconds": remaining_seconds(child, clock()), "daily_minutes_limit": child.daily_minutes_limit}

    def check_pc_owner(pc_id: str | None, child: Child) -> None:
        if pc_id and pc_owners.get(pc_id, child.id) != child.id:
            raise HTTPException(403, "这不是你的语音连接")

    async def negotiate(request: SmallWebRTCRequest, child: Child, on_new=None) -> dict:
        async def on_connection(connection) -> None:
            pc_owners[connection.pc_id] = child.id

            @connection.event_handler("closed")
            async def forget(conn) -> None:
                pc_owners.pop(conn.pc_id, None)

            if on_new:
                on_new(connection)

        answer = await webrtc.handle_web_request(request=request, webrtc_connection_callback=on_connection)
        if answer is None:
            raise HTTPException(500, "语音连接建立失败")
        if settings.public_ip:
            answer = {**answer, "sdp": announce_public_ip(answer["sdp"], settings.public_ip)}
        return answer

    async def supervise(child_id: int, handle: SessionHandle, plan: SessionPlan, transport) -> None:
        try:
            await run_session(transport, plan, db, handle)
        finally:
            live_sessions.release(child_id, handle)

    @app.post("/api/offer")
    async def offer(request: SmallWebRTCRequest, background_tasks: BackgroundTasks,
                    child: Annotated[Child, Depends(require_child)], topic: str | None = None) -> dict:
        check_pc_owner(request.pc_id, child)
        if request.pc_id in pc_owners:
            # 已有连接的重新协商，不是新会话
            return await negotiate(request, child)

        async with live_sessions.claim(child.id) as handle:
            # 旧会话已结束并落库，这时算的剩余时长和"是否已结清"才准
            plan = plan_session(child, await learning.brief(child), topic)

            def start(connection) -> None:
                handle.disconnect = connection.disconnect
                background_tasks.add_task(supervise, child.id, handle, plan, webrtc_transport(connection))

            return await negotiate(request, child, on_new=start)

    @app.patch("/api/offer")
    async def ice_candidate(request: SmallWebRTCPatchRequest,
                            child: Annotated[Child, Depends(require_child)]) -> dict:
        check_pc_owner(request.pc_id, child)
        await webrtc.handle_patch_request(request)
        return {"status": "success"}

    def same_origin(conn: HTTPConnection) -> bool:
        # 浏览器跨站发起的 WebSocket 也会带上同站 Cookie，所以只认本站页面发起的连接
        origin = conn.headers.get("origin")
        return bool(origin) and urlsplit(origin).netloc == conn.headers.get("host")

    @app.websocket("/api/ws")
    async def websocket_session(websocket: WebSocket) -> None:
        """WebRTC 连不上时的备用线路：音频和 RTVI 消息都走这条 WebSocket，会话逻辑与 /api/offer 相同。

        先接受连接再检查，这样拒绝原因能随关闭帧送到浏览器（关闭码 4000 + HTTP 状态码）。
        """
        async def close_socket() -> None:
            # 传输收尾时可能已经关过（RuntimeError），或浏览器已经断开（WebSocketDisconnect）
            with suppress(RuntimeError, WebSocketDisconnect):
                await websocket.close()

        await websocket.accept()
        try:
            if not same_origin(websocket):
                raise HTTPException(403, "请从 VocaKin 页面进入聊天")
            child = require_child(current_identity(websocket))
            async with live_sessions.claim(child.id) as handle:
                plan = plan_session(child, await learning.brief(child), websocket.query_params.get("topic"))
                transport = websocket_transport(websocket)
                handle.disconnect = close_socket
        except HTTPException as e:
            await websocket.close(code=4000 + e.status_code, reason=e.detail)
            return
        try:
            await supervise(child.id, handle, plan, transport)
        finally:
            await close_socket()

    return app


def mount_frontend(app: FastAPI) -> None:
    """托管 web/dist。没有构建产物时跳过，方便只跑后端测试。"""
    dist = config.WEB_DIST_DIR
    if not (dist / "index.html").exists():
        return
    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise HTTPException(404)
        candidate = (dist / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(dist.resolve()):
            return FileResponse(candidate)
        return FileResponse(dist / "index.html")
