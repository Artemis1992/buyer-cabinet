"""Создание отдельной учётной записи сотрудника только из закрытого терминала."""

import asyncio
import sqlite3
import sys
from getpass import getpass

from pydantic import ValidationError

from . import auth, storage
from .schemas import Registration


async def main() -> None:
    """Проверяет ввод и запрещает изменение существующей записи."""
    if not sys.stdin.isatty():
        raise SystemExit("Требуется интерактивный терминал")
    database = storage.database_path()
    storage.prepare_user(database)
    try:
        account = Registration(email=input("Почта нового менеджера: ").strip(),
                               password=getpass("Пароль (12–128 символов): "),
                               confirmation=getpass("Повторите пароль: "))
        await storage.initialize(database)
        password_hash = await asyncio.to_thread(auth.PASSWORDS.hash, account.password.get_secret_value())
        await storage.create_manager(database, account.email.casefold(), password_hash)
    except ValidationError:
        raise SystemExit("Проверьте адрес, длину и совпадение паролей.") from None
    except (ValueError, sqlite3.IntegrityError):
        raise SystemExit("Адрес занят или зарезервирован. Существующий профиль не изменён.") from None
    print("Менеджер создан. Откройте /account и войдите с указанными данными.")


if __name__ == "__main__":
    asyncio.run(main())
