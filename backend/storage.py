"""Схема SQLite и выборки с ограничением по владельцу."""

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import aiosqlite

from . import catalog
from .observability import operation
from .schemas import Item, ItemPreview, Order, OrderRef, OrderSummary, Profile, RequestedItem

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / ".local"
DATABASE = LOCAL / "buyers.sqlite3"
DEMO_EMAILS = ("first@example.com", "second@example.com")


def database_path() -> Path:
    """Выбирает один файл для сервера и CLI, отказываясь от работы без тома в облаке."""
    mode = os.getenv("BUYER_MODE", "local")
    if mode == "local" and not os.getenv("RAILWAY_SERVICE_ID"):
        return DATABASE
    if mode != "cloud" or os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") != "/data":
        raise RuntimeError("Для облачного запуска нужен постоянный том /data")
    folder = Path("/data")
    # Для привязанных каталогов Linux is_mount() не всегда отличает том от обычной папки.
    mounts = Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines()
    if not any(line.split()[4] == "/data" for line in mounts) or folder.is_symlink():
        raise RuntimeError("Том /data не подключён")
    target = folder / "buyers.sqlite3"
    if target.is_symlink() or (folder / "private").is_symlink():
        raise RuntimeError("Перенаправление хранилища запрещено")
    return target


def prepare_user(path: Path) -> None:
    """После монтирования отдаёт каталог штатному пользователю контейнера и снимает права root."""
    if os.getenv("BUYER_MODE") == "cloud" and os.getuid() == 0:
        os.chown(path.parent, 10001, 10001)
        os.setgroups([])
        os.setgid(10001)
        os.setuid(10001)
        os.umask(0o077)


@dataclass(frozen=True)
class Account:
    """Внутренняя запись пользователя, недоступная сериализации через API."""

    id: str
    email: str
    password_hash: str


async def initialize(path: Path) -> None:
    """Обновляет чистую или существующую базу, не переписывая исходные записи."""
    path.parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(path) as db:
        await db.execute("BEGIN IMMEDIATE")
        version = (await db.execute_fetchall("PRAGMA user_version"))[0][0]
        if version not in (0, 1, 2):
            raise RuntimeError("Неизвестная версия хранилища")
        if version == 0:
            await db.execute("""CREATE TABLE accounts (
                id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL)""")
            await db.execute("""CREATE TABLE orders (
                number TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES accounts(id),
                payload TEXT NOT NULL)""")
        if version < 2:
            await db.execute("""ALTER TABLE accounts ADD COLUMN role TEXT NOT NULL DEFAULT 'buyer'
                              CHECK (role IN ('buyer','manager'))""")
            # payload остаётся неизменным. Черновик и документ разделены с момента миграции.
            await db.execute("ALTER TABLE orders ADD COLUMN handler TEXT REFERENCES accounts(id)")
            await db.execute("ALTER TABLE orders ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
            await db.execute("ALTER TABLE orders ADD COLUMN draft TEXT")
            await db.execute("ALTER TABLE orders ADD COLUMN published TEXT")
            await db.execute("ALTER TABLE orders ADD COLUMN document BLOB")
            await db.execute("PRAGMA user_version = 2")
        await db.commit()


async def available(path: Path) -> bool:
    """Проверяет обе таблицы по существующему файлу без создания пустой базы."""
    async with aiosqlite.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1) as db:
        await db.execute_fetchall("SELECT accounts.role, orders.version FROM accounts, orders LIMIT 0")
    return True


async def register(path: Path, email: str, password_hash: str) -> None:
    """Атомарно добавляет пользователя без прав на ранее созданные заявки."""
    with operation("sqlite.register"):
        async with aiosqlite.connect(path) as db:
            await db.execute(
                "INSERT INTO accounts (id,email,password_hash) VALUES (?,?,?) ON CONFLICT(email) DO NOTHING",
                (uuid4().hex, email, password_hash),
            )
            await db.commit()


async def lookup(path: Path, email: str) -> Account | None:
    """Ищет учётную запись по нормализованному адресу для проверки пароля."""
    with operation("sqlite.account"):
        async with aiosqlite.connect(path) as db:
            rows = await db.execute_fetchall(
                "SELECT id, email, password_hash FROM accounts WHERE email = ?", (email,)
            )
            return Account(*rows[0]) if rows else None


async def create_manager(path: Path, email: str, password_hash: str) -> None:
    """Создаёт новую запись. Занятый адрес не меняет роль или пароль владельца."""
    if email in DEMO_EMAILS:
        raise ValueError("Этот адрес зарезервирован")
    async with aiosqlite.connect(path) as db:
        await db.execute("INSERT INTO accounts (id,email,password_hash,role) VALUES (?,?,?,'manager')",
                         (uuid4().hex, email, password_hash))
        await db.commit()


async def profile(path: Path, owner: str) -> Profile | None:
    """Возвращает адрес действующего владельца без хеша."""
    with operation("sqlite.profile"):
        async with aiosqlite.connect(path) as db:
            rows = await db.execute_fetchall("SELECT email, role FROM accounts WHERE id = ?", (owner,))
            return Profile(email=rows[0][0], role=rows[0][1]) if rows else None


async def create_order(path: Path, owner: str, rows: list[RequestedItem], keys: dict[str, str],
                       products: dict[str, catalog.Product]) -> OrderRef:
    """Выделяет номер и сохраняет все позиции текущего покупателя одной транзакцией."""
    items = [
        Item(id=index, **row.model_dump(), status="pending", supplierName=None, supplierSku=None,
             unitPriceKopecks=None, lineTotalKopecks=None, shippingEta=None)
        for index, row in enumerate(rows, 1)
    ]
    estimate = catalog.estimate(items, keys, products)
    with operation("sqlite.create_order"):
        async with aiosqlite.connect(path) as db:
            await db.execute("PRAGMA foreign_keys = ON")
            # Блокировка до чтения номера исключает гонку двух одновременных сохранений.
            await db.execute("BEGIN IMMEDIATE")
            rows = await db.execute_fetchall("SELECT MAX(CAST(number AS INTEGER)) FROM orders")
            number = str(max(rows[0][0] or 0, 1_000_000) + 1)
            order = Order(
                number=number, items=items, currency="RUB", totalCount=len(items), processedCount=0,
                totalKopecks=None, payer=None, paymentStatus=None, invoice=None,
                processingNote="Заявка получена. Менеджер проверит список.",
                productIds=keys, estimate=estimate, created=datetime.now(timezone.utc).isoformat(),
            )
            await db.execute("INSERT INTO orders (number, owner, payload) VALUES (?, ?, ?)",
                             (number, owner, order.model_dump_json()))
            await db.commit()
            return OrderRef.model_validate(order, from_attributes=True)


def checked_order(number: str, payload: str) -> Order:
    """Сверяет ключ записи и исключает публичный пример из личных заявок."""
    order = Order.model_validate_json(payload)
    if order.number != number or number == "853933":
        raise ValueError("Нарушена связь с документом")
    return order


def with_estimate(order: Order, products: dict[str, catalog.Product]) -> Order:
    """Для старых записей вычисляет оценку при чтении, сохраняя документы неизменными."""
    if order.estimate is None:
        order.estimate = catalog.estimate(order.items, order.productIds, products, legacy=True)
    return order


async def summaries(path: Path, owner: str, products: dict[str, catalog.Product],
                    *, queue: bool = False) -> list[OrderSummary]:
    """Одной выборкой получает заявки владельца и возвращает проверенные итоги."""
    with operation("sqlite.orders"):
        async with aiosqlite.connect(path) as db:
            condition = "(handler IS NULL OR handler = ?)" if queue else "owner = ?"
            rows = await db.execute_fetchall(
                "SELECT number, COALESCE(published,payload), handler IS NOT NULL FROM orders "
                f"WHERE {condition} AND number != '853933' ORDER BY CAST(number AS INTEGER) DESC", (owner,)
            )
    result = []
    for number, payload, assigned in rows:
        order = with_estimate(checked_order(number, payload), products)
        reference = OrderRef.model_validate(order, from_attributes=True)
        # Двух строк достаточно для списка. Отдельные запросы к каждой карточке не нужны.
        preview = [ItemPreview.model_validate(item, from_attributes=True) for item in order.items[:2]]
        result.append(OrderSummary(
            **reference.model_dump(), preview=preview, created=order.created, assigned=bool(assigned),
            estimatedTotalKopecks=order.estimate.totalKopecks,
            unpricedCount=order.estimate.unpricedCount, paymentStatus=order.paymentStatus,
            started=bool(assigned or order.processedCount),
            invoiceNumber=order.invoice.number if order.invoice else None,
        ))
    return result


async def read_order(path: Path, owner: str, number: str, products: dict[str, catalog.Product]) -> Order | None:
    """Ищет и повторно валидирует только документ текущего владельца."""
    with operation("sqlite.order"):
        async with aiosqlite.connect(path) as db:
            rows = await db.execute_fetchall(
                "SELECT COALESCE(published,payload), handler IS NOT NULL FROM orders WHERE owner = ? AND number = ?", (owner, number)
            )
        if not rows:
            return None
        order = with_estimate(checked_order(number, rows[0][0]), products)
        order.started = bool(rows[0][1] or order.processedCount)
        return order


async def pdf_file(path: Path, owner: str, number: str) -> bytes | None:
    """Читает новый документ только для владельца. Старый файл обслуживается отдельно."""
    async with aiosqlite.connect(path) as db:
        rows = await db.execute_fetchall(
            "SELECT document FROM orders WHERE owner=? AND number=?", (owner, number)
        )
        return rows[0][0] if rows else None


async def seed_accounts(path: Path, hashes: tuple[str, str], order: Order) -> None:
    """Заменяет только зарезервированную пару, отзывая доступ старых идентификаторов."""
    async with aiosqlite.connect(path) as db:
        await db.execute("PRAGMA foreign_keys = ON")
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            "DELETE FROM orders WHERE owner IN (SELECT id FROM accounts WHERE email IN (?,?))",
            DEMO_EMAILS,
        )
        await db.execute("DELETE FROM accounts WHERE email IN (?,?)", DEMO_EMAILS)
        owners = [uuid4().hex, uuid4().hex]
        await db.executemany("INSERT INTO accounts (id,email,password_hash) VALUES (?,?,?)", list(zip(owners, DEMO_EMAILS, hashes)))
        await db.execute("INSERT INTO orders (number,owner,payload) VALUES (?,?,?)", (order.number, owners[0], order.model_dump_json()))
        await db.commit()
