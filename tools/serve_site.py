"""Открывает размещённый на Railway каталог в системном браузере."""

import webbrowser

from build_site import ACCOUNT_URL


def main() -> None:
    """Открывает кабинет без запуска локальных серверов или контейнеров."""
    if not webbrowser.open(ACCOUNT_URL):
        print(ACCOUNT_URL)


if __name__ == "__main__":
    main()
