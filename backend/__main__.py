"""Запуск демонстрационного сервера только на локальном компьютере."""

import argparse
import os
import secrets
from urllib.parse import urlsplit

import uvicorn

from .auth import Settings
from .main import create_app
from .observability import enable_log_file
from .storage import LOCAL


def main() -> None:
    """Генерирует временный ключ процесса и отключает журнал исходных адресов."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-http", action="store_true", help="Разрешить HTTP только на 127.0.0.1")
    args = parser.parse_args()
    os.environ.setdefault("BUYER_SECRET", secrets.token_urlsafe(48))
    settings = Settings.environment(args.local_http)
    if settings.secure:
        parser.error("Для запуска без TLS укажите локальный HTTP-адрес и --local-http")
    if os.getenv("BUYER_LOG_FILE") == "1":
        enable_log_file(LOCAL / "logs")
    uvicorn.run(create_app(settings), host="127.0.0.1", port=urlsplit(settings.origin).port,
                access_log=False, log_level="critical", proxy_headers=False, ws="none")


if __name__ == "__main__":
    main()
