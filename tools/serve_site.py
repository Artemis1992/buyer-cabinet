"""Локальный просмотр публичной сборки с помощью стандартного HTTP-сервера."""

import argparse
import re
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from typing import BinaryIO
from urllib.parse import urlsplit

SITE = Path(__file__).resolve().parents[1] / ".local" / "site"


class PublicHandler(SimpleHTTPRequestHandler):
    """Обслуживает каталог статической сборки без журнала исходных URL."""

    def log_message(self, format: str, *args: object) -> None:
        """Пропускает стандартные сообщения с адресом клиента и параметрами запроса."""

    def list_directory(self, path: str) -> None:
        """Скрывает листинг каталогов."""
        self.send_error(404)


class CabinetPreview(PublicHandler):
    """Добавляет вход только при совместном запуске локальной статики и кабинета."""

    def send_head(self) -> BinaryIO | None:
        """Вставляет ссылку в локальный ответ, не записывая адрес в сборку."""
        if urlsplit(self.path).path not in {"/", "/index.html"}:
            return super().send_head()
        page = (Path(self.directory) / "index.html").read_text(encoding="utf-8")
        page = re.sub(r' data-account="[^"]*"', "", page)
        content = page.replace('data-mode="static"', 'data-mode="static" data-account="http://127.0.0.1:8053/account"').encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        return BytesIO(content)


def main() -> None:
    """Запускает просмотр только на адресе обратной петли."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8054)
    parser.add_argument("--with-account", action="store_true", help="Показать вход в кабинет на порту 8053")
    args = parser.parse_args()
    if SITE.resolve() != SITE or not (SITE / "index.html").is_file():
        parser.error("Сначала запустите tools/build_site.py")
    handler = partial(CabinetPreview if args.with_account else PublicHandler, directory=str(SITE))
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
