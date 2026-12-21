"""Создаёт единственный переход со статического хостинга в каталог на Railway."""

from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / ".local" / "site"
FRONTEND = (
    "index.html", "styles.css", "boot.js", "ui.js", "order.js", "materials.js",
    "account.js", "api.js", "manager.js", "catalog.js",
    "catalog-map.json", "assets/potok.svg", "assets/fonts/Inter-Regular.woff",
    "assets/fonts/Inter-Bold.woff", "assets/fonts/INTER.md", "assets/fonts/OFL.txt",
    *(f"assets/products/{i}.webp" for i in range(1, 11)),
)
MATERIALS = ("order.json", "invoice-demo.pdf")


CATALOG_PATH = "/account#catalog"
ACCOUNT_URL = "https://web-production-5a987f24.up.railway.app" + CATALOG_PATH


def redirect_html() -> str:
    """Направляет прежние закладки на фиксированный адрес без анализа параметров ссылки."""
    return f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta http-equiv="refresh" content="0; url={ACCOUNT_URL}">
<title>Поток · Каталог</title>
</head>
<body><a href="{ACCOUNT_URL}">Открыть каталог «Поток»</a></body>
</html>
"""


def build() -> None:
    """Заменяет ранее собранные файлы переходом, сохраняя защиту от посторонних путей."""
    known = set(FRONTEND) | {"materials/" + name for name in MATERIALS}
    if SITE.resolve() != SITE:
        raise ValueError("Путь сборки перенаправлен")
    for existing in SITE.rglob("*"):
        if existing.resolve() != existing or (existing.is_file() and existing.stat().st_nlink > 1) or (
            not existing.is_dir() and existing.relative_to(SITE).as_posix() not in known
        ):
            raise ValueError("В .local/site есть посторонние файлы или ссылки")
    SITE.parent.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=SITE.parent) as temporary:
        stage = Path(temporary) / "site"
        stage.mkdir()
        (stage / "index.html").write_text(redirect_html(), encoding="utf-8", newline="\n")
        previous = Path(temporary) / "previous"
        if SITE.exists():
            SITE.rename(previous)
        try:
            stage.rename(SITE)
        except OSError:
            if previous.exists():
                previous.rename(SITE)
            raise
    print(f"Готов переход в каталог из {SITE}")


if __name__ == "__main__":
    build()
