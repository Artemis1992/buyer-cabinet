"""Печать личной заявки и отдельного подтверждённого счёта с общими шрифтами и таблицей."""

from datetime import datetime
from html import escape
from io import BytesIO
from pathlib import Path
from threading import Lock

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer

from .schemas import Order

_PDF_LOCK = Lock()
_GREEN = colors.HexColor("#075B4D")
_INK = colors.HexColor("#18332E")


def _text(value: object) -> str:
    """Проверяет обязательный текст и экранирует разметку ReportLab."""
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise ValueError("Не заполнено поле счёта")
    text = " ".join(str(value).split())
    if not text or len(text) > 500 or not text.isprintable():
        raise ValueError("Проверьте содержимое и длину поля счёта")
    return escape(text, quote=False)


def _rub(kopecks: int) -> str:
    """Выводит сумму без преобразования в дробное число."""
    rubles, cents = divmod(kopecks, 100)
    return f"{rubles:,}".replace(",", " ") + f",{cents:02}"


def _rows(order: dict, body: ParagraphStyle) -> tuple[list, int, list]:
    """Считает суммы заново и отделяет позиции без предложения."""
    rows = [["№", "Предложение поставщика", "Кол-во", "Цена, ₽", "Сумма, ₽"]]
    price_style = ParagraphStyle("Цена", parent=body, alignment=TA_RIGHT, fontSize=8.5)
    total = 0
    waiting = []
    for index, item in enumerate(order["items"], 1):
        qty = item["quantity"]
        if type(qty) is not int or qty <= 0:
            raise ValueError("Количество должно быть целым и положительным")
        amount = f"{qty} {_text(item['unit'])}"
        price = item.get("unitPriceKopecks")
        if item["status"] == "pending":
            if price is not None or item.get("lineTotalKopecks") is not None:
                raise ValueError("У ожидающей позиции не может быть цены или суммы")
            waiting.append(f"№ {index} · {_text(item['clientName'])}, {amount}")
            continue
        if item["status"] != "matched" or type(price) is not int or price <= 0:
            raise ValueError("Проверьте статус и цену подобранного товара")
        line = qty * price
        stated = item.get("lineTotalKopecks", line)
        if type(stated) is not int or stated != line:
            raise ValueError("Сумма строки не совпадает с расчётом")
        total += line
        name = _text(item["supplierName"])
        details = " · ".join(_text(item[k]) for k in ("supplierSku", "shippingEta") if item.get(k))
        if details:
            name += f'<br/><font color="#516D66" size="8">{details}</font>'
        rows.append([
            str(index), Paragraph(name, body), Paragraph(amount, body),
            Paragraph(_rub(price), price_style), Paragraph(_rub(line), price_style),
        ])
    stated = order.get("totalKopecks", total)
    if not total or type(stated) is not int or stated != total:
        raise ValueError("Нет подобранных товаров или не совпадает итог")
    return rows, total, waiting


def _fonts(font_dir: Path) -> None:
    """Регистрирует кириллические шрифты внутри общей блокировки ReportLab."""
    for weight in ("Regular", "Bold"):
        name = f"Inter-{weight}"
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(font_dir / f"{name}.ttf")))


def render_invoice(order: dict, *, font_dir: Path) -> bytes:
    """Возвращает PDF новой заявки. Оригинальный файл работодателя выдаётся отдельно."""
    # Реестр шрифтов ReportLab общий для всех потоков одного процесса.
    with _PDF_LOCK:
        _fonts(font_dir)
        return _document(order)


def _document(order: dict) -> bytes:
    """Собирает ведомость с повторяющейся шапкой и выделенным итогом."""
    if order.get("currency", "RUB") != "RUB":
        raise ValueError("Счёт можно выставить только в рублях")
    body = ParagraphStyle("Строка", fontName="Inter-Regular", fontSize=9, leading=12, textColor=_INK)
    title = ParagraphStyle("Заголовок", parent=body, fontName="Inter-Bold", fontSize=19, leading=24)
    sub = ParagraphStyle("Подпись", parent=body, fontName="Inter-Bold", textColor=_GREEN, spaceAfter=5)
    payer = order["payer"]
    rows, total, waiting = _rows(order, body)
    story = [
        Paragraph(f'Заявка № {_text(order["number"])}', sub),
        Paragraph(f'Счёт № {_text(order["invoice"]["number"])}', title),
        Spacer(1, 14),
        Paragraph("Поставщик · ООО Учебный поставщик", body),
        Paragraph(f'Плательщик · {_text(payer["name"])}', body),
    ]
    labels = {"inn": "ИНН", "kpp": "КПП", "address": "Адрес", "email": "Эл. почта"}
    info = [f"{label} {_text(payer[key])}" for key, label in labels.items() if payer.get(key)]
    if info:
        story.append(Paragraph(" · ".join(info), body))
    story.append(Spacer(1, 18))
    money = ParagraphStyle("Итого", parent=sub, fontSize=10, alignment=TA_RIGHT)
    rows.append(["", f"Итого за {len(rows) - 1} из {len(order['items'])}", "", "",
                 Paragraph(_rub(total) + " ₽", money)])
    story.append(_table(rows))
    if waiting:
        story.extend([Spacer(1, 18), Paragraph("Ожидают подбора и не включены в счёт", sub)])
        story.extend(Paragraph(line, body) for line in waiting)
    return _build(story, "Учебный счёт", "Учебный счёт. Не для оплаты")


def _table(rows: list) -> LongTable:
    """Повторяет шапку при переносе и оставляет итог рядом с последней строкой."""
    style = [
        ("FONT", (0, 0), (-1, -1), "Inter-Regular", 8.5),
        ("TEXTCOLOR", (0, 0), (-1, -1), _INK),
        ("ALIGN", (3, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LINEBELOW", (0, 1), (-1, -2), 0.5, colors.HexColor("#DCE6E2")),
        ("BACKGROUND", (0, 0), (-1, 0), _GREEN),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#E7F5EE")),
        ("FONT", (0, -1), (-1, -1), "Inter-Bold", 10),
        ("NOSPLIT", (0, -2), (-1, -1)),
    ]
    return LongTable(rows, colWidths=[26, 221, 64, 80, 120], style=style, repeatRows=1)


def _build(story: list, title: str, note: str) -> bytes:
    """Формирует документ в памяти без общих временных файлов."""
    def margins(canvas: Canvas, doc: SimpleDocTemplate) -> None:
        """На каждой странице отмечает учебное назначение документа."""
        canvas.setFillColor(_GREEN)
        canvas.setFont("Inter-Bold", 9)
        canvas.drawString(42, A4[1] - 38, note)
        canvas.setFont("Inter-Regular", 8)
        canvas.drawRightString(A4[0] - 42, 32, f"Страница {doc.page}")

    stream = BytesIO()
    doc = SimpleDocTemplate(
        stream, pagesize=A4, leftMargin=36, rightMargin=36,
        topMargin=51, bottomMargin=48, title=title,
    )
    doc.build(story, onFirstPage=margins, onLaterPages=margins)
    return stream.getvalue()


def _stage(order: Order) -> str:
    """Определяет статус по подтверждённым данным без чтения черновика."""
    if order.processedCount == order.totalCount:
        return "Всё подобрано"
    if order.processedCount:
        return "Часть подобрана"
    return "Подбор товаров" if order.started else "Заявка получена"


def render_request(order: Order, email: str) -> bytes:
    """Печатает состав и предварительные цены даже после появления счёта."""
    with _PDF_LOCK:
        _fonts(Path(__file__).with_name("fonts"))
        return _request_document(order, email)


def _request_document(order: Order, email: str) -> bytes:
    """Добавляет в заявку все позиции, в том числе без ориентировочной цены."""
    estimate = order.estimate
    if estimate is None:
        raise ValueError("Нет предварительного расчёта")
    estimate.check(order.items)
    body = ParagraphStyle("Товар", fontName="Inter-Regular", fontSize=9, leading=13, textColor=_INK)
    title = ParagraphStyle("Заявка", parent=body, fontName="Inter-Bold", fontSize=19, leading=25)
    amount = ParagraphStyle("Цена", parent=body, alignment=TA_RIGHT, fontSize=8.5)
    total = ParagraphStyle("Итог", parent=amount, fontName="Inter-Bold", textColor=_GREEN, fontSize=10)
    created = "Дата не указана"
    if order.created:
        created = datetime.fromisoformat(order.created).astimezone().strftime("%d.%m.%Y в %H:%M UTC%z")
    story = [
        Paragraph(f"Заявка № {order.number}", title),
        Spacer(1, 12),
        Paragraph(f"Дата оформления · {created}", body),
        Paragraph(f"Покупатель · {_text(email)}", body),
    ]
    if order.payer:
        payer = order.payer.model_dump()
        fields = {"name": "Плательщик", "inn": "ИНН", "kpp": "КПП", "address": "Адрес"}
        details = [f"{label} · {_text(payer[k])}" for k, label in fields.items() if payer.get(k)]
        story.append(Paragraph(" · ".join(details), body))
    story.extend([
        Paragraph(f"Статус обработки · {_stage(order)}", body),
        Spacer(1, 16), Paragraph("Предварительный расчёт по каталогу", body), Spacer(1, 6),
    ])
    rows = [["№", "Товар и характеристики", "Кол-во", "Цена, ₽", "Сумма, ₽"]]
    for index, item in enumerate(order.items, 1):
        line = estimate.lines[str(item.id)]
        name = _text(item.clientName)
        if line.features:
            name += f'<br/><font color="#516D66" size="8">{_text(line.features)}</font>'
        price = _rub(line.unitPriceKopecks) if line.unitPriceKopecks is not None else "Уточняется"
        subtotal = _rub(line.lineTotalKopecks) if line.lineTotalKopecks is not None else "Вне расчёта"
        rows.append([str(index), Paragraph(name, body), Paragraph(f"{item.quantity} {_text(item.unit)}", body),
                     Paragraph(price, amount), Paragraph(subtotal, amount)])
    label = _rub(estimate.totalKopecks) + " ₽" if estimate.totalKopecks is not None else "Уточняется"
    rows.append(["", "Предварительная стоимость", "", "", Paragraph(label, total)])
    story.extend([_table(rows), Spacer(1, 14)])
    if estimate.unpricedCount:
        story.append(Paragraph("Позиции без цены исключены из расчёта. Итоговая сумма может измениться.", body))
    story.append(Paragraph("Окончательная стоимость указывается в отдельном счёте менеджера.", body))
    return _build(story, f"Заявка № {order.number}", "Поток · Заявка покупателя. Документ не является счётом на оплату.")
