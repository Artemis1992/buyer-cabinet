"""Сеансы, проверка паролей, ограничение запросов и проверка источника запросов."""

import hashlib
import hmac
import os
import re
import secrets
import time
from ipaddress import ip_address, ip_network
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import jwt
from fastapi import HTTPException, Request, Response
from pwdlib import PasswordHash
from redis.asyncio import Redis

from tools.build_site import CATALOG_PATH

from .observability import operation
from .storage import DATABASE, database_path, profile
from .schemas import Profile

PASSWORDS = PasswordHash.recommended()
COOKIE = "buyer_session"
ALGORITHM = "HS256"
ISSUER = "buyer-cabinet"
AUDIENCE = "buyer-local"
REFRESH_COOKIE = "buyer_refresh"
ACCESS_LIFETIME = 12 * 60 * 60
SESSION_LIFETIME = 7 * 24 * 60 * 60
ROTATE_SCRIPT = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
redis.call('SET', KEYS[1], ARGV[2], 'KEEPTTL')
return 1
"""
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
    redis_url: str | None = field(default=None, repr=False)
    cloud_port: int | None = None

    def __post_init__(self) -> None:
        """Разрешает HTTP только по явному флагу и на адресе обратной петли."""
        if len(self.secret.encode()) < 32:
            raise ValueError("Задайте случайный секрет длиной минимум 32 байта")
        if self.cloud_port is not None:
            if self.allow_local_http or not 1 <= self.cloud_port <= 65535:
                raise ValueError("Облачный режим требует HTTPS и порт процесса")
            if not re.fullmatch(r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.up\.railway\.app", self.origin):
                raise ValueError("Укажите точный HTTPS-адрес сервиса Railway")
            if not re.fullmatch(r"redis://default:[a-f0-9]{64,128}@redis\.railway\.internal:6379", self.redis_url or ""):
                raise ValueError("Требуется закрытый Redis с паролем")
            return
        if self.redis_url is not None:
            raise ValueError("Для локального Redis используйте порт")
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
        database = database_path()
        if os.getenv("BUYER_MODE") == "cloud":
            # В Railway хранится полная ссылка. Браузер отправляет Origin без пути и фрагмента.
            # Снимаем только известное окончание, остальные адреса проверит строгий шаблон.
            origin = os.environ["BUYER_ORIGIN"].removesuffix(CATALOG_PATH)
            return cls(secret=os.environ["BUYER_SECRET"], origin=origin,
                       allow_local_http=local_http, database=database, cloud_port=int(os.environ["PORT"]),
                       redis_url=os.environ["BUYER_REDIS_URL"])
        return cls(
            database=database, secret=os.environ["BUYER_SECRET"],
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


def client_address(request: Request) -> str:
    """Берёт адрес от внутреннего прокси Railway, не доверяя цепочке X-Forwarded-For."""
    host = request.client.host if request.client else "unknown"
    if request.app.state.settings.cloud_port is None:
        return host
    headers = request.headers
    values = headers.getlist("x-real-ip")
    if len(values) != 1 or headers.getlist("x-forwarded-proto") != ["https"] or "%" in values[0]:
        return host
    try:
        peer = ip_address(host)
        # Только внутренний прокси Railway сообщает адрес клиента для лимита.
        if peer.is_private or peer in ip_network("100.64.0.0/10"):
            return str(ip_address(values[0]))
    except ValueError:
        pass
    return host


async def limit(request: Request) -> None:
    """Атомарно считает попытки на минуту, скрывая адрес источника в ключе Redis."""
    settings = request.app.state.settings
    host = client_address(request)
    digest = hmac.digest(settings.secret.encode(), host.encode(), hashlib.sha256).hex()
    key = settings.namespace + "limit:" + digest
    with operation("redis.limit"):
        count = await request.app.state.redis.eval(LIMIT_SCRIPT, 1, key)
    if count > ATTEMPTS:
        raise HTTPException(429, "Слишком много попыток. Повторите через минуту.")


def session_key(settings: Settings, session_id: str) -> str:
    """Отделяет сессии приложения от тестовых ключей."""
    return settings.namespace + "session:" + session_id


def deadlines(response: Response, access: int, end: int) -> None:
    """Сообщает вкладке сроки по часам сервера без передачи токенов в JavaScript."""
    response.headers["X-Server-Time"] = str(int(time.time()))
    response.headers["X-Access-Expires"] = str(access)
    response.headers["X-Session-Expires"] = str(end)


@dataclass(frozen=True)
class Grant:
    """Хранит в Redis только идентификаторы, срок сеанса и отпечаток refresh-токена."""

    owner: str
    end: int
    token_id: str
    digest: str = field(repr=False)

    def encode(self) -> str:
        """Собирает одну запись для атомарной замены пары токенов."""
        return f"{self.owner}:{self.end}:{self.token_id}:{self.digest}"

    @classmethod
    def decode(cls, value: str | None) -> "Grant":
        """Отклоняет удалённый или просроченный сеанс даже при задержке очистки Redis."""
        parts = (value or "").split(":")
        if len(parts) != 4 or not parts[1].isdigit() or int(parts[1]) <= time.time():
            raise HTTPException(401, "Войдите в кабинет")
        return cls(parts[0], int(parts[1]), parts[2], parts[3])


async def issue(response: Response, settings: Settings, redis: Redis, owner: str,
                previous: Grant | None = None, session_id: str | None = None) -> None:
    """При входе открывает сеанс, при обновлении заменяет токены до исходного срока."""
    now = int(time.time())
    sid = session_id or uuid4().hex
    end = previous.end if previous else now + SESSION_LIFETIME
    if now >= end:
        raise HTTPException(401, "Войдите в кабинет")
    access = min(now + ACCESS_LIFETIME, end)
    refresh = sid + "." + secrets.token_urlsafe(32)
    grant = Grant(owner, end, uuid4().hex, hashlib.sha256(refresh.encode()).hexdigest())
    payload = {
        "sub": owner, "sid": sid, "jti": grant.token_id, "iss": ISSUER, "aud": AUDIENCE,
        "iat": now, "exp": access,
    }
    token = jwt.encode(payload, settings.secret, algorithm=ALGORITHM)
    key = session_key(settings, sid)
    with operation("redis.issue"):
        if previous:
            # Одновременный выход или обновление в другой вкладке побеждает запоздалый запрос.
            if not await redis.eval(ROTATE_SCRIPT, 1, key, previous.encode(), grant.encode()):
                raise HTTPException(401, "Войдите в кабинет")
        elif not await redis.set(key, grant.encode(), exat=end, nx=True):
            raise HTTPException(503, "Не удалось открыть сеанс")
    deadlines(response, access, end)
    response.set_cookie(COOKIE, token, max_age=access - now, httponly=True,
                        secure=settings.secure, samesite="strict", path="/api")
    response.set_cookie(REFRESH_COOKIE, refresh, max_age=end - now, httponly=True,
                        secure=settings.secure, samesite="strict", path="/api/auth")


async def refresh_grant(request: Request) -> tuple[str, Grant]:
    """Проверяет отдельный случайный ключ даже после истечения JWT."""
    token = request.cookies.get(REFRESH_COOKIE, "")
    if not re.fullmatch(r"[0-9a-f]{32}\.[A-Za-z0-9_-]{43}", token):
        raise HTTPException(401, "Войдите в кабинет")
    sid = token.split(".")[0]
    key = session_key(request.app.state.settings, sid)
    with operation("redis.refresh"):
        grant = Grant.decode(await request.app.state.redis.get(key))
    if not hmac.compare_digest(grant.digest, hashlib.sha256(token.encode()).hexdigest()):
        raise HTTPException(401, "Войдите в кабинет")
    return sid, grant


async def renew(request: Request, response: Response) -> Profile:
    """Повторно проверяет профиль и меняет оба токена одной сессии."""
    sid, grant = await refresh_grant(request)
    settings = request.app.state.settings
    account = await profile(settings.database, grant.owner)
    if account is None:
        raise HTTPException(401, "Войдите в кабинет")
    await issue(response, settings, request.app.state.redis, grant.owner, grant, sid)
    return account


@dataclass(frozen=True)
class Session:
    """Проверенный профиль и два независимых срока действия."""

    owner: str
    key: str
    expires: int
    end: int
    profile: Profile


async def active_session(request: Request) -> Session:
    """Проверяет подпись, срок, владельца и текущий номер токена при каждом запросе."""
    settings = request.app.state.settings
    denied = HTTPException(401, "Войдите в кабинет", headers={"X-Access-Required": "1"})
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
    sid = claims.get("sid", claims["jti"])
    if not all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value)
               for value in (sid, claims["sub"], claims["jti"])):
        raise denied
    key = session_key(settings, sid)
    with operation("redis.session"):
        stored = await request.app.state.redis.get(key)
    if "sid" not in claims and stored == claims["sub"]:
        # Ранее выданные JWT работают только до собственного срока без права продления.
        end = claims["exp"]
    else:
        try:
            grant = Grant.decode(stored)
        except HTTPException:
            raise denied from None
        if (grant.owner, grant.token_id) != (claims["sub"], claims["jti"]) or claims["exp"] > grant.end:
            raise denied
        end = grant.end
    account = await profile(settings.database, claims["sub"])
    if account is None:
        raise denied
    return Session(claims["sub"], key, claims["exp"], end, account)


async def revoke(request: Request, response: Response) -> None:
    """Закрывает весь сеанс даже при истёкшем JWT и удаляет обе cookie."""
    settings = request.app.state.settings
    try:
        key = (await active_session(request)).key
    except HTTPException as exc:
        if exc.status_code != 401:
            raise
        sid, _ = await refresh_grant(request)
        key = session_key(settings, sid)
    with operation("redis.revoke"):
        await request.app.state.redis.delete(key)
    for name, path in ((COOKIE, "/api"), (REFRESH_COOKIE, "/api/auth")):
        response.delete_cookie(name, path=path, secure=settings.secure, httponly=True, samesite="strict")
