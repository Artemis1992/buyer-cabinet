"""Назначение ответственного, изолированная подготовка предложений и выпуск счёта."""

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError

from . import auth, storage
from .invoice_pdf import render_invoice
from .observability import operation
from .schemas import Draft, Invoice, Offer, Order, OrderSummary, PrivatePayer, Record, Version, WorkOrder

router = APIRouter(prefix="/api/manager/orders")
protected = [Depends(auth.check_origin)]
FONTS = Path(__file__).with_name("fonts")


@dataclass
class Job:
    """Хранит внутренний снимок для расчёта. В ответ менеджеру уходит только карточка."""

    order: Order
    email: str
    version: int
    assigned: bool
    offers: list[Offer]

    def view(self) -> WorkOrder:
        """Исключает персональные данные и содержимое документа из ответа."""
        return WorkOrder(
            number=self.order.number, items=self.order.items, productIds=self.order.productIds,
            assigned=self.assigned, version=self.version, offers=self.offers,
            invoiceNumber=self.order.invoice.number if self.order.invoice else None,
        )


async def manager(session: Annotated[auth.Session, Depends(auth.active_session)]) -> auth.Session:
    """Проверяет действующую роль из базы при каждом запросе."""
    if session.profile.role != "manager":
        raise HTTPException(403, "Требуется роль менеджера")
    return session


Manager = Annotated[auth.Session, Depends(manager)]


def conflict() -> HTTPException:
    """Не раскрывает чужое назначение при конфликте двух редакторов."""
    return HTTPException(409, "Заявка изменилась. Обновите данные.")


async def load(db: aiosqlite.Connection, number: str, employee: str) -> Job:
    """Читает только свободную либо закреплённую за текущим сотрудником заявку."""
    rows = await db.execute_fetchall("""
        SELECT COALESCE(o.published, o.payload), a.email, o.version, o.handler, o.draft
        FROM orders o JOIN accounts a ON a.id=o.owner
        WHERE o.number=? AND o.number!='853933' AND (o.handler IS NULL OR o.handler=?)
    """, (number, employee))
    if not rows:
        raise HTTPException(404, "Заявка не найдена")
    payload, email, version, handler, draft = rows[0]
    offers = Draft.model_validate_json(draft).offers if draft else []
    return Job(storage.checked_order(number, payload), email, version, bool(handler), offers)


def check(job: Job, body: Version) -> None:
    """Проверяет версию, назначение и возможность продолжить подбор."""
    if not job.assigned or job.version != body.expectedVersion or job.order.processedCount == job.order.totalCount:
        raise conflict()


def proposal(job: Job, offers: list[Offer]) -> Order:
    """Заново считает согласованный снимок с учётом уже подтверждённых позиций."""
    order = job.order.model_copy(deep=True)
    pending = {item.id: item for item in order.items if item.status == "pending"}
    for offer in offers:
        item = pending.pop(offer.lineId, None)
        if not item:
            raise HTTPException(422, "Позиция отсутствует или уже включена в счёт")
        item.status = "matched"
        item.supplierName = offer.supplierName
        item.supplierSku = offer.supplierSku
        item.shippingEta = offer.shippingEta
        item.unitPriceKopecks = offer.unitPriceKopecks
        item.lineTotalKopecks = item.quantity * item.unitPriceKopecks

    order.started = True
    order.partialBefore = bool(order.processedCount)
    order.processedCount = order.totalCount - len(pending)
    order.totalKopecks = sum(row.lineTotalKopecks or 0 for row in order.items)
    order.payer = order.payer or PrivatePayer(
        name=f"Покупатель по заявке № {order.number}", email=job.email,
        note="Почта владельца заявки. Учебный документ без банковских реквизитов.",
    )
    order.invoice = Invoice(
        number=f"DEMO-{order.number}", url=f"/api/orders/{order.number}/invoice",
        filename=f"invoice-{order.number}.pdf", isTraining=True, note="Учебный счёт. Не для оплаты",
    )
    order.paymentStatus = "unpaid"
    order.processingNote = "Итог может измениться." if pending else "Все товары подобраны."
    try:
        return Order.model_validate(order.model_dump())
    except ValidationError:
        raise HTTPException(422, "Проверьте предложения и общую сумму") from None


@router.get("")
async def inbox(request: Request, session: Manager) -> list[OrderSummary]:
    """Показывает доступную очередь одной компании."""
    return await storage.summaries(request.app.state.settings.database, session.owner, request.app.state.products, queue=True)


@router.get("/{number}")
async def detail(request: Request, number: str, session: Manager) -> WorkOrder:
    """Возвращает назначение и рабочие строки менеджера."""
    async with aiosqlite.connect(request.app.state.settings.database) as db:
        return (await load(db, number, session.owner)).view()


@router.post("/{number}/start", dependencies=protected)
async def start(request: Request, number: str, session: Manager, body: Record) -> WorkOrder:
    """Закрепляет свободную заявку за первым сотрудником, не меняя владельца."""
    async with aiosqlite.connect(request.app.state.settings.database) as db:
        await db.execute("BEGIN IMMEDIATE")
        job = await load(db, number, session.owner)
        if job.assigned or job.order.totalCount == job.order.processedCount:
            raise conflict()
        await db.execute("UPDATE orders SET handler=?, version=version+1 WHERE number=? AND handler IS NULL",
                         (session.owner, number))
        result = await load(db, number, session.owner)
        await db.commit()
        return result.view()


@router.put("/{number}/draft", dependencies=protected)
async def save(request: Request, number: str, body: Draft, session: Manager) -> WorkOrder:
    """По версии заменяет черновик целиком. Пустой набор снимает все неподтверждённые строки."""
    async with aiosqlite.connect(request.app.state.settings.database) as db:
        await db.execute("BEGIN IMMEDIATE")
        job = await load(db, number, session.owner)
        check(job, body)
        if body.offers:
            proposal(job, body.offers)
        await db.execute("UPDATE orders SET draft=?, version=version+1 WHERE number=?",
                         (body.model_dump_json(), number))
        result = await load(db, number, session.owner)
        await db.commit()
        return result.view()


@router.post("/{number}/invoice", dependencies=protected)
async def publish(request: Request, number: str, body: Version, session: Manager) -> WorkOrder:
    """Генерирует PDF вне блокировки и публикует документ и снимок одной транзакцией."""
    database = request.app.state.settings.database
    async with aiosqlite.connect(database) as db:
        job = await load(db, number, session.owner)
    check(job, body)
    if not job.offers:
        raise HTTPException(422, "Нет новых предложений")
    order = proposal(job, job.offers)
    with operation("pdf.render"):
        data = await asyncio.to_thread(render_invoice, order.model_dump(), font_dir=FONTS)
    if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-1024:]:
        raise HTTPException(500, "Не удалось сформировать документ")
    # Пока строился PDF, мог завершиться сеанс или измениться черновик.
    if await auth.active_session(request) != session:
        raise HTTPException(401, "Войдите в кабинет")
    async with aiosqlite.connect(database) as db:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute("""
            UPDATE orders SET published=?, document=?, draft=NULL, version=version+1
            WHERE number=? AND handler=? AND version=? AND draft IS NOT NULL
        """, (order.model_dump_json(), data, number, session.owner, body.expectedVersion))
        if cursor.rowcount != 1:
            raise conflict()
        result = await load(db, number, session.owner)
        await db.commit()
        return result.view()
