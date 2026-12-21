"""Подготовка двух локальных профилей и отдельного учебного счёта."""

import asyncio
import sys
from getpass import getpass
from pathlib import Path
from tempfile import TemporaryDirectory

from . import storage
from .invoice_pdf import render_invoice
from .auth import PASSWORDS
from .schemas import Order


def sample() -> Order:
    """Создаёт собственный снимок с другим номером и учебными реквизитами."""
    path = storage.ROOT / "docs/materials/order.json"
    data = Order.model_validate_json(path.read_bytes()).model_dump()
    number = "900001"
    data["number"] = number
    data["payer"].update(name="Учебный покупатель 1", email=storage.DEMO_EMAILS[0])
    data["invoice"].update(number="DEMO-" + number, filename=f"invoice-{number}.pdf",
                           url=f"/api/orders/{number}/invoice")
    return Order.model_validate(data)


def make_invoice(order: Order, target: Path) -> None:
    """Сохраняет отдельный файл старого формата хранения с общим оформлением счёта."""
    target.write_bytes(render_invoice(order.model_dump(), font_dir=Path(__file__).with_name("fonts")))


async def prepare(database: Path, first: str, second: str) -> None:
    """Готовит документ до замены профилей и сохраняет его целиком."""
    await storage.initialize(database)
    order = sample()
    folder = database.parent / "private"
    folder.mkdir(exist_ok=True)
    hashes = (await asyncio.to_thread(PASSWORDS.hash, first), await asyncio.to_thread(PASSWORDS.hash, second))
    with TemporaryDirectory(dir=folder) as temp:
        output = Path(temp) / "sample.pdf"
        await asyncio.to_thread(make_invoice, order, output)
        output.replace(folder / order.invoice.filename)
    await storage.seed_accounts(database, hashes, order)


def read_password(email: str) -> str:
    """Запрашивает пароль дважды, не выводя его на экран."""
    if not sys.stdin.isatty():
        raise SystemExit("Введите пароль из интерактивного терминала")
    while True:
        password = getpass(f"Пароль для {email} (12–128 символов): ")
        if 12 <= len(password) <= 128 and password == getpass("Повторите пароль: "):
            return password
        print("Проверьте длину и совпадение паролей.")


if __name__ == "__main__":
    asyncio.run(prepare(storage.DATABASE, *(read_password(email) for email in storage.DEMO_EMAILS)))
    print("Учебные профили подготовлены.")
