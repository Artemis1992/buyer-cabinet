"""Дополнительные заявки только для изолированных тестовых покупателей."""

import asyncio
from pathlib import Path

import aiosqlite

from backend import storage
from backend.schemas import Order
from backend.seed import make_invoice, sample


async def attach_order(database: Path, email: str, number: str, buyer: int) -> Order:
    """Вставляет отдельную заявку и создаёт её документ во временной папке теста."""
    if database.resolve().parent == storage.DATABASE.resolve().parent:
        raise ValueError("Требуется отдельная тестовая база")
    account = await storage.lookup(database, email)
    if not account:
        raise ValueError("Покупатель ещё не зарегистрирован")
    data = sample().model_dump()
    data["number"] = number
    data["payer"].update(
        name=f"Учебный покупатель {buyer}", email=email, inn=str(buyer).zfill(10),
        kpp=str(buyer).zfill(9), address=f"Учебный адрес, дом {buyer}",
    )
    data["invoice"].update(number="DEMO-" + number, filename=f"invoice-{number}.pdf",
                           url=f"/api/orders/{number}/invoice")
    # Разные суммы выявляют случайную подстановку документа первого владельца.
    if buyer == 2:
        row = data["items"][0]
        row["quantity"] = 1
        row["lineTotalKopecks"] = row["unitPriceKopecks"]
        data["totalKopecks"] = sum(item["lineTotalKopecks"] for item in data["items"] if item["status"] == "matched")
    order = Order.model_validate(data)
    folder = database.parent / "private"
    folder.mkdir(exist_ok=True)
    await asyncio.to_thread(make_invoice, order, folder / order.invoice.filename)
    async with aiosqlite.connect(database) as db:
        await db.execute("INSERT INTO orders (number, owner, payload) VALUES (?,?,?)", (number, account.id, order.model_dump_json()))
        await db.commit()
    return order
