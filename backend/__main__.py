"""Запуск кабинета локально или за HTTPS-прокси Railway."""

import argparse
import os
import secrets
from urllib.parse import urlsplit

import uvicorn

from .auth import Settings
from .main import create_app
from .observability import enable_log_file
from .storage import LOCAL, prepare_user


def main() -> None:
    """В облаке требует постоянный ключ и слушает внутренний порт контейнера."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-http", action="store_true", help="Разрешить HTTP только на 127.0.0.1")
    args = parser.parse_args()
    if not args.local_http and os.getenv("BUYER_MODE", "local") == "local":
        parser.error("Для локального запуска укажите --local-http")
    if args.local_http and os.getenv("BUYER_MODE", "local") == "local":
        os.environ.setdefault("BUYER_SECRET", secrets.token_urlsafe(48))
    settings = Settings.environment(args.local_http)
    cloud = settings.cloud_port is not None
    if settings.secure and not cloud:
        parser.error("Для запуска без TLS укажите локальный HTTP-адрес и --local-http")
    prepare_user(settings.database)
    if not cloud and os.getenv("BUYER_LOG_FILE") == "1":
        enable_log_file(LOCAL / "logs")
    uvicorn.run(create_app(settings), host="0.0.0.0" if cloud else "127.0.0.1",
                port=settings.cloud_port or urlsplit(settings.origin).port,
                access_log=False, log_level="critical", proxy_headers=False, ws="none")


if __name__ == "__main__":
    main()
