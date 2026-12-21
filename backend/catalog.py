"""Варианты из исходной заявки и проверка выбора перед сохранением."""

import json
from pathlib import Path

from .schemas import Estimate, EstimateLine, Item, NewOrder, Order, PositiveNumber, Record, RequestedItem


class Product(Record):
    """Определяет доступные свойства товара для выбора в кабинете."""

    sourceItemId: int
    productId: str
    clientName: str
    unit: str
    category: str
    diameter: str
    length: int | None
    angle: int | None
    onRequest: bool
    unitPriceKopecks: PositiveNumber | None


class PricedProduct(Product):
    """Содержит исходную заготовку для менеджера без количества покупателя."""

    supplierName: str | None
    supplierSku: str | None
    shippingEta: str | None


def dimensions(path: Path) -> dict[int, dict]:
    """Берёт параметры из той же таблицы, что и публичный интерфейс."""
    variants = json.loads((path / "catalog-map.json").read_text(encoding="utf-8"))
    return {item["sourceItemId"]: item for item in variants}


def load(path: Path) -> dict[str, PricedProduct]:
    """Связывает характеристики только с присутствующими в исходнике товарами."""
    order = Order.model_validate_json(path.read_bytes())
    products = {}
    sizes = dimensions(Path(__file__).resolve().parents[1] / 'frontend')
    for row in order.items:
        if row.id not in sizes:
            continue
        size = sizes[row.id]
        category, diameter = size["category"], "DN " + size["dn"]
        length = size["lengthMm"] // 1000 if size["lengthMm"] else None
        angle = size["angleDeg"]
        key = f"product-{row.id}"
        products[key] = PricedProduct(
            supplierName=row.supplierName, supplierSku=row.supplierSku,
            unitPriceKopecks=row.unitPriceKopecks, shippingEta=row.shippingEta,
            sourceItemId=row.id, productId=key, clientName=row.clientName, unit=row.unit, category=category,
            diameter=diameter, length=length, angle=angle, onRequest=row.status == "pending",
        )
    return products


def resolve(order: NewOrder, products: dict[str, Product]) -> list[RequestedItem]:
    """Подставляет исходное название и единицу, сохраняя свободные строки как есть."""
    rows = []
    seen = set()
    for item in order.items:
        if isinstance(item, RequestedItem):
            rows.append(item)
            continue
        product = products.get(item.productId)
        if product is None or item.productId in seen:
            raise ValueError("Неизвестный или повторный вариант")
        seen.add(item.productId)
        rows.append(RequestedItem(clientName=product.clientName, unit=product.unit, quantity=item.quantity))
    return rows


def estimate(items: list[Item], keys: dict[str, str], products: dict[str, Product],
             *, legacy: bool = False) -> Estimate:
    """Считает только известные цены серверного каталога на момент оформления."""
    lines = {}
    total = 0
    missing = 0
    for item in items:
        key = keys.get(str(item.id))
        product = products.get(key) if key else None
        # В старых записях нет ключей. Догадываться о диаметре по части названия нельзя.
        if legacy and not key:
            exact = [p for p in products.values() if (p.clientName, p.unit) == (item.clientName, item.unit)]
            product = exact[0] if len(exact) == 1 else None
        features = []
        if product:
            features.append(product.diameter)
            if product.length:
                features.append(f"{product.length} м")
            if product.angle:
                features.append(f"{product.angle}°")
        price = product.unitPriceKopecks if product else None
        amount = None if price is None else price * item.quantity
        if amount is None:
            missing += 1
        else:
            total += amount
        lines[str(item.id)] = EstimateLine(
            features=" · ".join(features), unitPriceKopecks=price, lineTotalKopecks=amount,
        )
    return Estimate(lines=lines, totalKopecks=total or None, unpricedCount=missing)
