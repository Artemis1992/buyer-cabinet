"""Сеансы, проверка паролей, ограничение запросов и привязка к локальному сайту."""

import hashlib
import hmac
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import jwt
from fastapi import HTTPException, Request, Response
from pwdlib import PasswordHash
from redis.asyncio import Redis

from .observability import operation
from .storage import DATABASE, profile
from .schemas import Profile

PASSWORDS = PasswordHash.recommended()
COOKIE = "buyer_session"
ALGORITHM = "HS256"
ISSUER = "buyer-cabinet"
AUDIENCE = "buyer-local"
LIFETIME = 900
ATTEMPTS = 10
LIMIT_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], 60) end
return count
"""


@dataclass(frozen=True)
class Settings:
    """Хранит настройки одного экземпляра, скрывая секрет из представления объекта."""

    secret: str = field(repr=False)
    origin: str = "http://127.0.0.1:8053"
    allow_local_http: bool = False
    database: Path = DATABASE
    redis_port: int = field(default_factory=lambda: int(os.getenv("BUYER_REDIS_PORT", "16853")))
    namespace: str = "buyer:853933:"

    def __post_init__(self) -> None:
        """Разрешает HTTP только по явному флагу и на адресе обратной петли."""
        if len(self.secret.encode()) < 32:
            raise ValueError("Задайте случайный секрет длиной минимум 32 байта")
        if not re.fullmatch(r"https?://127\.0\.0\.1:[1-9][0-9]{0,4}", self.origin):
            raise ValueError("Для локального режима нужен точный адрес 127.0.0.1 с портом")
        if not self.secure and not self.allow_local_http:
            raise ValueError("Для локального HTTP нужен флаг --local-http")
        if not urlsplit(self.origin).port or not 0 < self.redis_port < 65536:
            raise ValueError("Недопустимый порт")

    @property
    def secure(self) -> bool:
        """Требует HTTPS для cookie на защищённом адресе."""
        return self.origin.startswith("https://")

    @classmethod
    def environment(cls, local_http: bool) -> "Settings":
        """Читает настройки из процесса запуска."""
        return cls(
            secret=os.environ["BUYER_SECRET"],
            origin=os.getenv("BUYER_ORIGIN", "http://127.0.0.1:8053"),
            allow_local_http=local_http,
            redis_port=int(os.getenv("BUYER_REDIS_PORT", "16853")),
        )


def check_origin(request: Request) -> None:
    """До обработки формы разрешает JSON только со своего сайта и с заголовком защиты."""
    headers = request.headers
    if headers.getlist("origin") != [request.app.state.settings.origin] or (
        headers.getlist("x-buyer-action") != ["1"]
    ):
        raise HTTPException(403, "Действие отклонено")
    if headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "Ожидается JSON")


async def limit(request: Request) -> None:
    """Атомарно считает попытки на минуту, скрывая адрес источника в ключе Redis."""
    settings = request.app.state.settings
    host = request.client.host if request.client else "unknown"
    digest = hmac.digest(settings.secret.encode(), host.encode(), hashlib.sha256).hex()
    key = settings.namespace + "limit:" + digest
    with operation("redis.limit"):
        count = await request.app.state.redis.eval(LIMIT_SCRIPT, 1, key)
    if count > ATTEMPTS:
        raise HTTPException(429, "Слишком много попыток. Повторите через минуту.")


def session_key(settings: Settings, token_id: str) -> str:
    """Отделяет сессии приложения от тестовых ключей."""
    return settings.namespace + "session:" + token_id


async def issue(response: Response, settings: Settings, redis: Redis, owner: str) -> None:
    """Подписывает идентификаторы и выдаёт cookie после подтверждённой записи с TTL."""
    now = int(time.time())
    token_id = uuid4().hex
    payload = {
        "sub": owner, "jti": token_id, "iss": ISSUER, "aud": AUDIENCE,
        "iat": now, "exp": now + LIFETIME,
    }
    token = jwt.encode(payload, settings.secret, algorithm=ALGORITHM)
    with operation("redis.issue"):
        # Абсолютный срок одинаков для Redis и JWT даже при задержке сети.
        saved = await redis.set(session_key(settings, token_id), owner, exat=payload["exp"], nx=True)
    if not saved:
        raise HTTPException(503, "Не удалось открыть сеанс")
    # Вкладка может вовремя скрыть сведения, не получая доступ к токену.
    response.headers["X-Session-Expires"] = str(payload["exp"])
    response.set_cookie(COOKIE, token, max_age=LIFETIME, httponly=True,
                        secure=settings.secure, samesite="strict", path="/api")


@dataclass(frozen=True)
class Session:
    """Два непрозрачных идентификатора, прошедших проверку подписи и состояния."""

    owner: str
    key: str
    expires: int
    profile: Profile


async def active_session(request: Request) -> Session:
    """Проверяет обязательные поля JWT и активность сессии перед каждой выборкой."""
    settings = request.app.state.settings
    denied = HTTPException(401, "Войдите в кабинет")
    token = request.cookies.get(COOKIE)
    if not token:
        raise denied
    try:
        claims = jwt.decode(
            token, settings.secret, algorithms=[ALGORITHM], audience=AUDIENCE, issuer=ISSUER,
            options={"require": ["iss", "aud", "sub", "jti", "iat", "exp"], "strict_aud": True},
        )
    except jwt.PyJWTError:
        raise denied from None
    if not all(re.fullmatch(r"[0-9a-f]{32}", claims[key]) for key in ("sub", "jti")):
        raise denied
    key = session_key(settings, claims["jti"])
    with operation("redis.session"):
        stored = await request.app.state.redis.get(key)
    if stored != claims["sub"]:
        raise denied
    account = await profile(settings.database, stored)
    if account is None:
        raise denied
    return Session(stored, key, claims["exp"], account)
