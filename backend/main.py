"""Сайт и API кабинета покупателя и очереди менеджера."""

import asyncio
import os
import secrets
import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import Receive, Scope, Send

from tools.build_site import CATALOG_PATH, FRONTEND

from . import auth, catalog, processing, storage
from .invoice_pdf import render_request
from .observability import RequestLog, enable_tracing, failure, operation
from .schemas import Login, NewOrder, Order, OrderRef, OrderSummary, Profile, Registration, SelectedItem

SessionDep = Annotated[auth.Session, Depends(auth.active_session)]
PUBLIC = storage.ROOT / "frontend"
MATERIALS = storage.ROOT / "docs/materials"
PROTECTED_POST = [Depends(auth.check_origin), Depends(auth.limit)]


class DocumentResponse(FileResponse):
    """Измеряет передачу приватного документа до завершения отправки."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Добавляет дочернюю операцию без пути или имени файла в трассе."""
        with operation("pdf.send"):
            await super().__call__(scope, receive, send)


async def buyer(session: SessionDep) -> auth.Session:
    """Отделяет личные заявки от очереди сотрудника."""
    if session.profile.role != "buyer":
        raise HTTPException(403, "Требуется роль покупателя")
    return session


Buyer = Annotated[auth.Session, Depends(buyer)]


async def owned_order(request: Request, number: str, session: Buyer) -> Order:
    """Применяет одно условие доступа и один ответ 404 к карточке и счёту."""
    order = await storage.read_order(request.app.state.settings.database, session.owner, number, request.app.state.products)
    if order is None:
        raise HTTPException(404, "Заявка не найдена")
    return order


OrderDep = Annotated[Order, Depends(owned_order)]


def create_app(settings: auth.Settings) -> FastAPI:
    """Собирает независимый экземпляр приложения с заданной базой и пространством ключей."""
    if os.getenv("BUYER_TRACE") == "1":
        enable_tracing()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        """Готовит SQLite и ленивый пул Redis, закрывает соединения при остановке."""
        await storage.initialize(settings.database)
        app.state.products = await asyncio.to_thread(catalog.load, MATERIALS / "order.json")
        app.state.dummy = await asyncio.to_thread(auth.PASSWORDS.hash, secrets.token_hex(32))
        timeout = 5 if settings.redis_url else 1
        options = dict(decode_responses=True, socket_connect_timeout=timeout,
                       socket_timeout=timeout, retry=Retry(NoBackoff(), 0))
        pool = (Redis.from_url(settings.redis_url, **options) if settings.redis_url
                else Redis(host="127.0.0.1", port=settings.redis_port, **options))
        async with pool as redis:
            app.state.redis = redis
            yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.include_router(processing.router)
    hosts = [urlsplit(settings.origin).hostname]
    if settings.cloud_port is not None:
        hosts.append("healthcheck.railway.app")

        @app.middleware("http")
        async def check_host(request: Request, call_next: Callable) -> Response:
            """Ограничивает служебное имя проверкой процесса, не расширяя Origin."""
            host = request.headers.getlist("host")
            if host not in ([hosts[0]], [hosts[0] + ":443"]) and not (
                request.url.path == "/health/live" and len(host) == 1
                and host[0].split(":")[0] == "healthcheck.railway.app"
            ):
                return Response(status_code=400)
            return await call_next(request)

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts, www_redirect=False)
    # Две одновременные операции Argon2 оставляют запас памяти на тарифе Free.
    hashing = asyncio.Semaphore(2)
    app.add_middleware(RequestLog)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        """Скрывает исходные значения полей при ошибке запроса."""
        return JSONResponse({"detail": "Проверьте формат и заполнение полей"}, status_code=422)

    @app.exception_handler(RedisError)
    async def disconnected(request: Request, exc: RedisError) -> JSONResponse:
        """Закрывает доступ при недоступности проверки сеанса."""
        failure(exc)
        return JSONResponse({"detail": "Сервис сеансов временно недоступен"}, status_code=503)

    @app.get("/health/live")
    async def live() -> dict[str, str]:
        """Подтверждает работу процесса без проверки его зависимостей."""
        return {"status": "ok"}

    @app.get("/health/ready")
    async def ready() -> JSONResponse:
        """Проверяет реальную доступность схемы SQLite и ответа PING."""
        try:
            with operation("sqlite.ready"):
                database_ok = await storage.available(settings.database)
        except (sqlite3.Error, OSError) as exc:
            failure(exc)
            database_ok = False
        try:
            with operation("redis.ping"):
                redis_ok = bool(await app.state.redis.ping())
        except RedisError as exc:
            failure(exc)
            redis_ok = False
        return JSONResponse({"sqlite": database_ok, "redis": redis_ok},
                            status_code=200 if database_ok and redis_ok else 503)

    @app.post("/api/auth/register", status_code=202, dependencies=PROTECTED_POST)
    async def register(body: Registration) -> dict[str, str]:
        """Даёт одинаковый ответ при новом и при уже занятом адресе."""
        email = body.email.casefold()
        async with hashing:
            password_hash = await asyncio.to_thread(auth.PASSWORDS.hash, body.password.get_secret_value())
        if email not in storage.DEMO_EMAILS:
            await storage.register(settings.database, email, password_hash)
        return {"detail": "Если адрес свободен, профиль создан. Войдите со своим паролем."}

    @app.post("/api/auth/login", dependencies=PROTECTED_POST)
    async def login(body: Login, response: Response) -> Profile:
        """Проверяет Argon2id вне цикла событий даже при отсутствии учётной записи."""
        account = await storage.lookup(settings.database, body.email.casefold())
        password_hash = account.password_hash if account else app.state.dummy
        with operation("password.verify"):
            async with hashing:
                valid = await asyncio.to_thread(auth.PASSWORDS.verify, body.password.get_secret_value(), password_hash)
        if not valid or not account:
            raise HTTPException(401, "Неверный адрес или пароль")
        await auth.issue(response, settings, app.state.redis, account.id)
        profile = await storage.profile(settings.database, account.id)
        if not profile:
            raise HTTPException(401, "Войдите в кабинет")
        return profile

    @app.post("/api/auth/refresh", dependencies=[Depends(auth.check_origin)])
    async def refresh(request: Request, response: Response) -> Profile:
        """Обновляет доступ из кабинета без повторного ввода пароля."""
        return await auth.renew(request, response)

    @app.post("/api/auth/logout", dependencies=[Depends(auth.check_origin)])
    async def logout(request: Request, response: Response) -> dict[str, str]:
        """Подтверждает завершение только после удаления активной записи."""
        await auth.revoke(request, response)
        return {"detail": "Сеанс завершён"}

    @app.get("/api/me")
    async def me(session: SessionDep) -> Profile:
        """Возвращает разрешённую часть профиля."""
        return session.profile

    @app.get("/api/auth/session")
    async def check_session(request: Request, response: Response) -> Profile | None:
        """При открытии формы разрешает анонимный просмотр без ошибки в консоли."""
        try:
            session = await auth.active_session(request)
            auth.deadlines(response, session.expires, session.end)
            return session.profile
        except HTTPException as exc:
            if exc.status_code == 401:
                if auth.REFRESH_COOKIE in request.cookies:
                    response.headers["X-Refresh-Available"] = "1"
                return None
            raise

    @app.get("/api/catalog")
    async def public_catalog() -> list[catalog.Product]:
        """Отдаёт гостю только поля покупателя из того же каталога."""
        return [catalog.Product(**{key: getattr(p, key) for key in catalog.Product.model_fields})
                for p in app.state.products.values()]

    @app.get("/api/products")
    async def products(session: SessionDep) -> list[catalog.PricedProduct | catalog.Product]:
        """Передаёт ориентировочные цены покупателю и предложения поставщиков менеджеру."""
        if session.profile.role == "manager":
            return list(app.state.products.values())
        return await public_catalog()

    @app.get("/api/orders")
    async def orders(request: Request, session: Buyer) -> list[OrderSummary]:
        """Возвращает сводки заявок текущего покупателя."""
        return await storage.summaries(settings.database, session.owner, request.app.state.products)

    @app.post("/api/orders", status_code=201, dependencies=[Depends(auth.check_origin)])
    async def save_order(body: NewOrder, session: Buyer) -> OrderRef:
        """Сохраняет список без внешней отправки от имени проверенного владельца."""
        try:
            rows = catalog.resolve(body, app.state.products)
        except ValueError as exc:
            raise HTTPException(422, "Проверьте выбранные товары") from exc
        keys = {str(index): row.productId for index, row in enumerate(body.items, 1)
                if isinstance(row, SelectedItem)}
        return await storage.create_order(settings.database, session.owner, rows, keys, app.state.products)

    @app.get("/api/orders/{number}")
    async def detail(order: OrderDep) -> Order:
        """Передаёт проверенную структуру заявки."""
        return order

    @app.get("/api/orders/{number}/pdf")
    async def request_pdf(request: Request, order: OrderDep, session: Buyer) -> Response:
        """Формирует PDF заявки с исходной оценкой и текущим статусом только для владельца."""
        with operation("pdf.request"):
            data = await asyncio.to_thread(render_request, order, session.profile.email)
        if await auth.active_session(request) != session:
            raise HTTPException(401, "Войдите в кабинет")
        with operation("pdf.send"):
            return Response(data, media_type="application/pdf", headers={
                "Content-Disposition": f'attachment; filename="order-{order.number}.pdf"',
            })

    @app.get("/api/orders/{number}/invoice")
    async def invoice(order: OrderDep, session: Buyer) -> Response:
        """Выбирает документ по проверенной серверной записи."""
        if order.invoice is None:
            raise HTTPException(404, "Заявка не найдена")
        document = await storage.pdf_file(settings.database, session.owner, order.number)
        if document is not None:
            with operation("pdf.send"):
                return Response(document, media_type="application/pdf", headers={
                    "Content-Disposition": f'attachment; filename="{order.invoice.filename}"',
                })
        path = settings.database.parent / "private" / order.invoice.filename
        if not path.is_file() or path.resolve() != path:
            raise HTTPException(404, "Документ недоступен")
        return DocumentResponse(path, filename=order.invoice.filename, media_type="application/pdf")

    @app.get("/")
    @app.get("/index.html")
    async def home() -> RedirectResponse:
        """Открывает каталог в единственном интерфейсе кабинета."""
        return RedirectResponse(CATALOG_PATH)

    @app.get("/account/")
    async def account_slash() -> RedirectResponse:
        """Сохраняет разрешение относительных путей к модулям и шрифтам."""
        return RedirectResponse("/account")

    @app.get("/account")
    async def account() -> HTMLResponse:
        """Загружает общую страницу гостя, покупателя и менеджера."""
        return HTMLResponse(await asyncio.to_thread((PUBLIC / "index.html").read_text, encoding="utf-8"))

    @app.get("/materials/{name}")
    async def public_document(name: str) -> FileResponse:
        """Исключает служебные файлы из каталога материалов."""
        if name not in {"order.json", "invoice-demo.pdf"}:
            raise HTTPException(404)
        return FileResponse(MATERIALS / name)

    @app.get("/{asset:path}")
    async def asset(asset: str) -> FileResponse:
        """Разрешает только общие ресурсы «Потока» и модули кабинета."""
        if asset not in FRONTEND or asset == "index.html":
            raise HTTPException(404)
        return FileResponse(PUBLIC / asset)

    return app
