"""Сборка публичной страницы из заданного списка файлов без серверных зависимостей."""

import re
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / ".local" / "site"
FRONTEND = (
    "index.html", "styles.css", "boot.js", "ui.js", "order.js", "materials.js",
    "catalog-map.json", "assets/potok.svg", "assets/fonts/Inter-Regular.woff",
    "assets/fonts/Inter-Bold.woff", "assets/fonts/INTER.md", "assets/fonts/OFL.txt",
    *(f"assets/products/{i}.webp" for i in range(1, 11)),
)
MATERIALS = ("order.json", "invoice-demo.pdf")


# Включаем кнопку только после проверки домена и входа через HTTPS.
ACCOUNT_URL = "https://web-production-5a987f24.up.railway.app/account"


def public_html(source: str, account: str) -> str:
    """Добавляет обычную ссылку на кабинет, оставляя страницу автономной."""
    marker = 'data-mode="static"'
    if not account:
        return source
    if not re.fullmatch(r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.up\.railway\.app/account", account):
        raise ValueError("Недопустимый адрес кабинета")
    if source.count(marker) != 1 or "data-account=" in source:
        raise ValueError("Проверьте шаблон публичной страницы")
    return source.replace(marker, f'{marker} data-account="{account}"')


def build(account: str = ACCOUNT_URL) -> None:
    """Копирует только публичные файлы и отклоняет постороннее содержимое сборки."""
    sources = {name: ROOT / "frontend" / name for name in FRONTEND}
    sources.update({"materials/" + name: ROOT / "docs/materials" / name for name in MATERIALS})
    if SITE.resolve() != SITE:
        raise ValueError("Путь сборки перенаправлен")
    for existing in SITE.rglob("*"):
        if existing.resolve() != existing or (existing.is_file() and existing.stat().st_nlink > 1) or (
            not existing.is_dir() and existing.relative_to(SITE).as_posix() not in sources
        ):
            raise ValueError("В .local/site есть посторонние файлы или ссылки")
    SITE.parent.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=SITE.parent) as temporary:
        stage = Path(temporary) / "site"
        for name, source in sources.items():
            target = stage / name
            if source.resolve() != source or not source.is_file():
                raise ValueError("Не найден ресурс сборки")
            target.parent.mkdir(parents=True, exist_ok=True)
            if name == "index.html" and account:
                html = public_html(source.read_text(encoding="utf-8"), account)
                target.write_text(html, encoding="utf-8", newline="\n")
                continue
            copyfile(source, target)
            if target.read_bytes() != source.read_bytes():
                raise ValueError("Ошибка копирования")
        previous = Path(temporary) / "previous"
        if SITE.exists():
            SITE.rename(previous)
        try:
            stage.rename(SITE)
        except OSError:
            if previous.exists():
                previous.rename(SITE)
            raise
    print(f"Готово: {len(sources)} файлов в {SITE}")


if __name__ == "__main__":
    build()
