"""密码哈希、API key 加解密、登录令牌。"""

import base64
import hashlib
import hmac
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from cryptography.fernet import Fernet

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


class KeyCipher:
    """用主密钥派生的 Fernet 加密 API key。主密钥可以是任意字符串，不要求本身是 Fernet 格式。"""

    def __init__(self, secret_key: str):
        derived = hmac.new(secret_key.encode(), b"vocakin/api-key", hashlib.sha256).digest()
        self._fernet = Fernet(base64.urlsafe_b64encode(derived))

    def encrypt(self, api_key: str) -> bytes:
        return self._fernet.encrypt(api_key.encode())

    def decrypt(self, token: bytes) -> str:
        return self._fernet.decrypt(token).decode()


def mask_key(api_key: str) -> str:
    return api_key[-4:]


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> str:
    """库里只存令牌哈希，库文件泄漏时拿不到可用的 Cookie。"""
    return hashlib.sha256(token.encode()).hexdigest()
