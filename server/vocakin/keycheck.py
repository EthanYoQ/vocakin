"""用一次列模型请求验证 API key。key 放在请求头里，不进 URL。"""

from dataclasses import dataclass

import httpx

from .config import KEY_TEST_TIMEOUT_SECONDS
from .models import Provider

CHECK_REQUESTS: dict[Provider, tuple[str, str, str]] = {
    # provider: (url, 头名, 头值前缀)
    "openai": ("https://api.openai.com/v1/models", "Authorization", "Bearer "),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/models", "x-goog-api-key", ""),
    # 豆包原型的会话用服务端环境变量里的 key，这里只能测家长填的方舟 key
    "doubao": ("https://ark.cn-beijing.volces.com/api/v3/models", "Authorization", "Bearer "),
    "seed": ("https://ark.cn-beijing.volces.com/api/v3/models", "Authorization", "Bearer "),
}


@dataclass(frozen=True)
class KeyCheckResult:
    ok: bool
    message: str


async def check_key(provider: Provider, api_key: str, client: httpx.AsyncClient | None = None) -> KeyCheckResult:
    url, header, prefix = CHECK_REQUESTS[provider]
    own_client = client is None
    client = client or httpx.AsyncClient(timeout=KEY_TEST_TIMEOUT_SECONDS)
    try:
        r = await client.get(url, headers={header: prefix + api_key})
    except httpx.HTTPError as e:
        return KeyCheckResult(False, f"连不上 {provider} 服务器：{type(e).__name__}")
    finally:
        if own_client:
            await client.aclose()
    if r.status_code == 200:
        return KeyCheckResult(True, "key 可用")
    if r.status_code in (400, 401, 403):
        return KeyCheckResult(False, f"key 无效或没有权限（HTTP {r.status_code}）")
    return KeyCheckResult(False, f"{provider} 返回异常状态 HTTP {r.status_code}，请稍后再试")
