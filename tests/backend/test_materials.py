"""Контроль исходных материалов, денежной арифметики и правил Pydantic."""

import csv
import json
import unittest
from zipfile import ZipFile

import pymupdf
from pydantic import ValidationError

from backend.schemas import Order
from backend.storage import ROOT

MATERIALS = ROOT / "docs/materials"


class MaterialTests(unittest.TestCase):
    """Сопоставляет все исходные значения и отвергает повреждённые копии."""

    def setUp(self) -> None:
        """Загружает свежий набор данных для каждого сценария."""
        self.data = json.loads((MATERIALS / "order.json").read_bytes())

    def test_csv(self) -> None:
        """Сравнивает все колонки по уникальному id, включая пустые значения."""
        order = Order.model_validate(self.data)
        with (ROOT / "data/positions.csv").open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 10)
        by_id = {int(row["id"]): row for row in rows}
        self.assertEqual(len(by_id), len(rows))
        for item in order.items:
            expected = {k: "" if v is None else str(v) for k, v in item.model_dump().items()}
            self.assertEqual(by_id[item.id], expected)

    def test_totals(self) -> None:
        """Проверяет сумму каждой строки и обоих частичных предложений."""
        order = Order.model_validate(self.data)
        self.assertEqual((order.number, order.paymentStatus), ("853933", "unpaid"))
        self.assertEqual((order.processedCount, order.totalCount, order.totalKopecks), (9, 10, 13178600))
        lines = [item.lineTotalKopecks for item in order.items]
        self.assertEqual(lines, [1630400, 2896000, 492000, 455000, 588000, 371000, 152000,
                                 4870000, 1724200, None])
        self.assertEqual(sum(lines[:4]), 5473400)
        self.assertEqual(order.items[-1].quantity, 4)

    def test_pdf(self) -> None:
        """Сверяет счёт с локальным архивом при наличии и с обязательными полями."""
        raw = (MATERIALS / "invoice-demo.pdf").read_bytes()
        if (ROOT / "materials.zip").is_file():
            with ZipFile(ROOT / "materials.zip") as archive:
                self.assertEqual(raw, archive.read("invoice-demo.pdf"))
        with pymupdf.open(stream=raw, filetype="pdf") as pdf:
            text = " ".join(pdf[0].get_text().split())
        for fragment in ("DEMO-853933", "131 786,00", "ожидает подбора", "не оплачено"):
            self.assertIn(fragment, text)

    def test_bad_arithmetic(self) -> None:
        """Отклоняет расхождение в одну копейку даже при исправленном итоге."""
        self.data["items"][0]["lineTotalKopecks"] += 1
        self.data["totalKopecks"] += 1
        with self.assertRaises(ValidationError):
            Order.model_validate(self.data)

    def test_duplicate(self) -> None:
        """Отклоняет повтор номера позиции."""
        self.data["items"][1]["id"] = 1
        with self.assertRaises(ValidationError):
            Order.model_validate(self.data)

    def test_pending(self) -> None:
        """Исключает частичное раскрытие предложения в ожидающей позиции."""
        self.data["items"][-1]["supplierSku"] = "DEMO"
        with self.assertRaises(ValidationError):
            Order.model_validate(self.data)

    def test_counters_and_types(self) -> None:
        """Проверяет итог, счётчики, типы, количество и совпадение номера документа."""
        for key in ("processedCount", "totalCount", "totalKopecks"):
            with self.subTest(key=key), self.assertRaises(ValidationError):
                Order.model_validate({**self.data, key: self.data[key] + 1})
        for quantity in (0, 1.5, True, "8"):
            with self.subTest(quantity=quantity), self.assertRaises(ValidationError):
                self.data["items"][0]["quantity"] = quantity
                Order.model_validate(self.data)
        self.data["items"][0]["quantity"] = 8
        self.data["invoice"]["number"] = "DEMO-1"
        with self.assertRaises(ValidationError):
            Order.model_validate(self.data)

    def test_offer_documents(self) -> None:
        """Отклоняет неполный счёт или подменённый путь к файлу готового предложения."""
        for name in ("payer", "invoice", "paymentStatus", "totalKopecks"):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                Order.model_validate({**self.data, name: None})
        for key, value in (("url", "/api/orders/900001/invoice"), ("filename", "invoice-900001.pdf")):
            with self.subTest(key=key), self.assertRaises(ValidationError):
                Order.model_validate({**self.data, "invoice": {**self.data["invoice"], key: value}})
