"""Локальный журнал и трассы HTTP по списку допустимых полей."""

import json
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache
from logging.handlers import RotatingFileHandler
from pathlib import Path
from datetime import UTC, datetime
from uuid import uuid4

from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import Span, get_current_span
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

request_id = ContextVar("request_id", default="")
provider = TracerProvider()
tracer = provider.get_tracer("buyer-cabinet")
file_logger = logging.getLogger("buyer.events")
file_logger.propagate = False


def enable_log_file(folder: Path) -> None:
    """Ограничивает журнал тремя файлами по 256 КиБ."""
    folder.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(folder / "events.log", maxBytes=262144, backupCount=2, encoding="utf-8")
    file_logger.setLevel(logging.INFO)
    file_logger.addHandler(handler)


def emit(event: str, level: str = "INFO", **fields: str | int | float) -> None:
    """Выводит событие без исходного запроса, значений полей и текстов исключений."""
    record = {
        "time": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "level": level, "event": event, "request_id": request_id.get(), **fields,
    }
    line = json.dumps(record, ensure_ascii=True, separators=(",", ":"))
    print(line, flush=True)
    if file_logger.handlers:
        file_logger.info(line)


class TerminalExporter(SpanExporter):
    """Печатает только безопасную часть завершённой операции."""

    def export(self, spans: tuple[ReadableSpan, ...]) -> SpanExportResult:
        """Связывает длительность дочернего вызова с родителем в том же запросе."""
        for span in spans:
            emit(
                "span", operation=span.name, trace_id=f"{span.context.trace_id:032x}",
                span_id=f"{span.context.span_id:016x}",
                parent=f"{span.parent.span_id:016x}" if span.parent else "",
                duration_ms=round((span.end_time - span.start_time) / 1_000_000, 3),
            )
        return SpanExportResult.SUCCESS


@cache
def enable_tracing() -> None:
    """Подключает однократный локальный вывод при явном включении трассировки."""
    provider.add_span_processor(SimpleSpanProcessor(TerminalExporter()))


@contextmanager
def operation(name: str) -> Iterator[Span]:
    """Запрещает SDK автоматически добавлять исключения с пользовательскими данными."""
    with tracer.start_as_current_span(
        name, record_exception=False, set_status_on_exception=False
    ) as span:
        yield span


def failure(exc: Exception) -> None:
    """Фиксирует класс ошибки и связь с текущей трассой."""
    context = get_current_span().get_span_context()
    emit("failure", "ERROR", error=type(exc).__name__, trace_id=f"{context.trace_id:032x}")


class RequestLog:
    """Измеряет обработку до отправки последнего байта, включая выдачу PDF."""

    def __init__(self, app: ASGIApp) -> None:
        """Сохраняет обёрнутое ASGI-приложение."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Передаёт безопасные заголовки и пишет шаблон маршрута после диспетчеризации."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        token = request_id.set(uuid4().hex)
        start = time.monotonic()
        status = 500
        started = False

        async def respond(message: Message) -> None:
            """Устанавливает идентификатор и исключает кеширование приватных ответов."""
            nonlocal status, started
            if message["type"] == "http.response.start":
                started = True
                status = message["status"]
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id.get()
                headers["Cache-Control"] = "no-store"
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                headers["Content-Security-Policy"] = (
                    "default-src 'self'; object-src 'none'; base-uri 'none'; "
                    "frame-ancestors 'none'; form-action 'self'"
                )
            if message["type"] == "http.response.body" and not message.get("more_body"):
                with operation("http.send"):
                    await send(message)
            else:
                await send(message)

        try:
            with operation("http.request") as span:
                try:
                    with operation("http.handle"):
                        await self.app(scope, receive, respond)
                except Exception as exc:
                    failure(exc)
                    if started:
                        raise RuntimeError("Передача ответа прервана") from None
                    error = JSONResponse({"detail": "Ошибка обработки заявки"}, status_code=500)
                    await error(scope, receive, respond)
                finally:
                    context = span.get_span_context()
                    method = scope["method"]
                    emit("http", method=method if method in {"GET", "POST", "PUT", "HEAD", "OPTIONS"} else "OTHER",
                         route=getattr(scope.get("route"), "path", "unknown"), status=status,
                         duration_ms=round((time.monotonic() - start) * 1000, 3),
                         trace_id=f"{context.trace_id:032x}", span_id=f"{context.span_id:016x}")
        finally:
            request_id.reset(token)
