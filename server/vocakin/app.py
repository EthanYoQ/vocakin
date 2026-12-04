"""FastAPI 应用：登录、家长接口、孩子接口、静态前端。"""

from datetime import timedelta
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config
from .db import Database
from .keycheck import check_key
from .models import Child, Level, Parent, Persona, Provider, Role, TurnMode
from .personas import personas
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


class ChildCreate(BaseModel):
    nickname: str = Field(min_length=1, max_length=32)
    grade: str = Field(min_length=1, max_length=16)
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=6, max_length=256)
    level: Level = "L1"
    daily_minutes_limit: int = Field(default=config.DEFAULT_DAILY_MINUTES, ge=1, le=240)
    turn_mode: TurnMode = "natural"


class ChildUpdate(BaseModel):
    nickname: str | None = Field(default=None, min_length=1, max_length=32)
    grade: str | None = Field(default=None, min_length=1, max_length=16)
    username: str | None = Field(default=None, min_length=3, max_length=64)
    password: str | None = Field(default=None, min_length=6, max_length=256)
    level: Level | None = None
    daily_minutes_limit: int | None = Field(default=None, ge=1, le=240)
    turn_mode: TurnMode | None = None


class KeyBody(BaseModel):
    provider: Provider
    api_key: str = Field(min_length=8, max_length=512)


class PersonaChoice(BaseModel):
    persona_id: str
    persona_name: str = Field(min_length=1, max_length=32)


class ChildView(BaseModel):
    """接口返回的孩子信息，不含密码哈希和 key 密文。"""

    id: int
    nickname: str
    grade: str
    username: str
    level: Level
    persona_id: str | None
    persona_name: str | None
    provider: Provider
    api_key_last4: str | None
    daily_minutes_limit: int
    turn_mode: TurnMode


class PersonaView(BaseModel):
    id: str
    default_name: str
    intro_line: str
    suitable_levels: list[Level]
    avatar_set: dict[str, str]


def persona_view(p: Persona) -> PersonaView:
    return PersonaView(id=p.id, default_name=p.default_name, intro_line=p.intro_line,
                       suitable_levels=list(p.suitable_levels), avatar_set=p.avatar_set)


def create_app(settings: config.Settings) -> FastAPI:
    db = Database(settings.db_path)
    db.close_dangling_sessions()
    cipher = KeyCipher(settings.secret_key)
    if settings.admin_username and settings.admin_password:
        if not db.get_parent_by_username(settings.admin_username):
            db.ensure_parent(settings.admin_username, hash_password(settings.admin_password))

    app = FastAPI(title="VocaKin")
    app.state.db = db
    app.state.cipher = cipher
    app.state.settings = settings

    def child_view(child: Child) -> ChildView:
        last4 = mask_key(cipher.decrypt(child.api_key_encrypted)) if child.api_key_encrypted else None
        return ChildView(
            id=child.id, nickname=child.nickname, grade=child.grade, username=child.username,
            level=child.level, persona_id=child.persona_id, persona_name=child.persona_name,
            provider=child.provider, api_key_last4=last4,
            daily_minutes_limit=child.daily_minutes_limit, turn_mode=child.turn_mode,
        )

    def current_identity(request: Request) -> tuple[Role, int]:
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

    # 登录

    @app.post("/api/login")
    def login(body: LoginBody, response: Response) -> dict:
        parent = db.get_parent_by_username(body.username)
        child = None if parent else db.get_child_by_username(body.username)
        user = parent or child
        if not user or not verify_password(user.password_hash, body.password):
            raise HTTPException(401, "用户名或密码不对")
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

    # 家长

    @app.get("/api/children")
    def list_children(parent: Annotated[Parent, Depends(require_parent)]) -> list[ChildView]:
        return [child_view(c) for c in db.list_children(parent.id)]

    @app.post("/api/children", status_code=201)
    def create_child(body: ChildCreate, parent: Annotated[Parent, Depends(require_parent)]) -> ChildView:
        try:
            child = db.create_child(
                parent.id, nickname=body.nickname, grade=body.grade, username=body.username,
                password_hash=hash_password(body.password), level=body.level,
                daily_minutes_limit=body.daily_minutes_limit, turn_mode=body.turn_mode,
            )
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        return child_view(child)

    @app.patch("/api/children/{child_id}")
    def update_child(body: ChildUpdate, child: Annotated[Child, Depends(owned_child)]) -> ChildView:
        changes = body.model_dump(exclude_none=True)
        if "password" in changes:
            changes["password_hash"] = hash_password(changes.pop("password"))
        try:
            return child_view(db.update_child(child.id, **changes))
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @app.put("/api/children/{child_id}/key")
    def save_key(body: KeyBody, child: Annotated[Child, Depends(owned_child)]) -> ChildView:
        encrypted = cipher.encrypt(body.api_key.strip())
        return child_view(db.update_child(child.id, provider=body.provider, api_key_encrypted=encrypted))

    @app.post("/api/children/{child_id}/key/test")
    async def test_key(child: Annotated[Child, Depends(owned_child)]) -> dict:
        if not child.api_key_encrypted:
            raise HTTPException(400, "还没有保存 API key")
        result = await check_key(child.provider, cipher.decrypt(child.api_key_encrypted))
        return {"ok": result.ok, "message": result.message}

    # 孩子

    @app.get("/api/personas")
    def list_personas(_: Annotated[Child, Depends(require_child)]) -> list[PersonaView]:
        return [persona_view(p) for p in personas().values()]

    @app.post("/api/me/persona")
    def choose_persona(body: PersonaChoice, child: Annotated[Child, Depends(require_child)]) -> ChildView:
        if body.persona_id not in personas():
            raise HTTPException(400, "没有这个伙伴")
        updated = db.update_child(child.id, persona_id=body.persona_id, persona_name=body.persona_name.strip())
        return child_view(updated)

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
