"""Проверки назначения, черновика и атомарного выпуска документов на временной базе."""

import asyncio
import io
import json
import secrets
import sqlite3
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import httpx
import pymupdf

from backend import auth, storage
from backend.main import create_app

PIPE = {"lineId": 1, "supplierName": "Труба ПВХ DN110, 2000 мм", "unitPriceKopecks": 90500}
TEE = {"lineId": 2, "supplierName": "Тройник DN160/110 45°", "unitPriceKopecks": 99950}


class ProcessingTests(unittest.IsolatedAsyncioTestCase):
    """Два покупателя и два сотрудника общаются через отдельные сеансы."""

    async def asyncSetUp(self) -> None:
        """Подготавливает отдельное хранилище и случайные секреты."""
        storage.LOCAL.mkdir(exist_ok=True)
        directory = self.enterContext(TemporaryDirectory(dir=storage.LOCAL))
        self.db = Path(directory) / "buyers.db"
        self.log = self.enterContext(redirect_stdout(io.StringIO()))
        self.settings = auth.Settings(secrets.token_hex(32), allow_local_http=True, database=self.db,
                                      namespace="buyer:test:" + uuid4().hex + ":")
        self.secret = secrets.token_hex(18)
        await self.boot()
        for nick in ("a", "b", "m", "n"):
            register = storage.create_manager if nick in ("m", "n") else storage.register
            await register(self.db, nick + "@example.com", auth.PASSWORDS.hash(self.secret))
        self.a = await self.login("a")
        self.m = await self.login("m")
        self.number = await self.create([{"productId": "product-2", "quantity": 2},
                                         {"productId": "product-10", "quantity": 1}])
        self.work = "/api/manager/orders/" + self.number
        self.card = "/api/orders/" + self.number

    async def boot(self) -> None:
        """Открывает новый экземпляр сервера с сохранённой базой."""
        self.app = create_app(self.settings)
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))

    async def login(self, nick: str) -> httpx.AsyncClient:
        """Возвращает независимый клиент с cookie указанного профиля."""
        client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url=self.settings.origin,
            headers={"Origin": self.settings.origin, "X-Buyer-Action": "1"},
        ))
        response = await client.post("/api/auth/login", json={
            "email": nick + "@example.com", "password": self.secret,
        })
        self.assertEqual(response.status_code, 200)
        return client

    async def create(self, items: list[dict]) -> str:
        """Получает номер новой заявки через API."""
        response = await self.a.post("/api/orders", json={"items": items})
        self.assertEqual(response.status_code, 201)
        return response.json()["number"]

    async def save(self, version: int, offers: list[dict], code: int = 200) -> None:
        """Отправляет выбранные строки с версией просмотренной карточки."""
        response = await self.m.put(self.work + "/draft", json={"expectedVersion": version, "offers": offers})
        self.assertEqual(response.status_code, code)
        if code == 200:
            self.assertEqual(response.json()["version"], version + 1)

    async def publish(self, version: int) -> int:
        """Запрашивает выпуск без передачи суммы и данных покупателя."""
        response = await self.m.post(self.work + "/invoice", json={"expectedVersion": version})
        return response.status_code

    async def document(self, expected: list[str], pages: int = 1) -> bytes:
        """Сверяет заголовки, принадлежность, переносы и текст PDF."""
        response = await self.a.get(self.card + "/invoice")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/pdf")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn(f"invoice-{self.number}.pdf", response.headers["content-disposition"])
        with pymupdf.open(stream=response.content, filetype="pdf") as pdf:
            self.assertGreaterEqual(len(pdf), pages)
            content = " ".join(" ".join(page.get_text() for page in pdf).split())
            for part in ["DEMO-" + self.number, "a@example.com", "Не для оплаты", "₽", *expected]:
                self.assertIn(part, content)
            if "Итого за 1 из 2" in expected:
                self.assertNotIn("Тройник", content.split("Итого за")[0])
        return response.content

    async def request_text(self, url: str) -> str:
        """Читает из защищённого ответа именно документ заявки."""
        result = await self.a.get(url + "/pdf")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers["content-type"], "application/pdf")
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertIn("order-" + url.split("/")[-1] + ".pdf", result.headers["content-disposition"])
        with pymupdf.open(stream=result.content, filetype="pdf") as doc:
            return " ".join(" ".join(p.get_text() for p in doc).split())

    async def test_estimate_snapshot(self) -> None:
        """Проверяет арифметику, запрет подмены и неизменность цены при пересмотре каталога."""
        choice = [{"productId": "product-1", "quantity": 1}, {"productId": "product-2", "quantity": 2},
                  {"productId": "product-10", "quantity": 1}]
        for field in ("unitPriceKopecks", "lineTotalKopecks", "estimatedTotalKopecks", "estimate", "totalKopecks"):
            for body in ({"items": choice, field: 1}, {"items": [{**choice[0], field: 1}]}):
                self.assertEqual((await self.a.post("/api/orders", json=body)).status_code, 422)
        number = await self.create(choice)
        url = "/api/orders/" + number
        before = (await self.a.get(url)).json()
        self.assertIsNone(before["totalKopecks"])
        quote = before["estimate"]
        self.assertEqual((quote["totalKopecks"], quote["unpricedCount"]), (384800, 1))
        self.assertEqual([q["lineTotalKopecks"] for q in quote["lines"].values()], [203800, 181000, None])
        self.assertIsNone(quote["lines"]["3"]["unitPriceKopecks"])
        self.assertEqual(quote["lines"]["3"]["features"], "DN 160/110 · 45°")
        self.assertEqual((await self.a.get(url + "/invoice")).status_code, 404)
        self.assertEqual((await self.m.get(url + "/pdf")).status_code, 403)
        other = await self.login("b")
        self.assertEqual((await other.get(url + "/pdf")).status_code, 404)
        await other.post("/api/auth/logout", json={})
        self.assertEqual((await other.get(url + "/pdf")).status_code, 401)
        await self.boot()
        self.app.state.products["product-1"].unitPriceKopecks = 1
        self.a = await self.login("a")
        self.assertEqual((await self.a.get(url)).json()["estimate"], quote)
        summary = (await self.a.get("/api/orders")).json()[0]
        self.assertEqual((summary["estimatedTotalKopecks"], summary["unpricedCount"]), (384800, 1))
        pdf = await self.request_text(url)
        for value in (number, "Дата оформления", "a@example.com", "Заявка получена", "DN 110 · 2 м",
                      "2 038,00", "905,00", "1 810,00", "3 848,00 ₽", "Уточняется", "Вне расчёта",
                      "не является счётом на оплату"):
            self.assertIn(value, pdf)
        self.assertNotIn("853933", pdf)
        self.assertNotIn("a@example.com", self.log.getvalue())

    async def test_estimate_and_final_invoice(self) -> None:
        """После публикации исходная оценка сохраняется даже при другой цене менеджера."""
        draft = [dict(PIPE, unitPriceKopecks=12345), TEE]
        await self.m.post(self.work + "/start", json={})
        await self.save(2, draft)
        interim = await self.request_text(self.card)
        self.assertIn("Подбор товаров", interim)
        self.assertNotIn("123,45", interim)
        self.assertEqual(await self.publish(3), 200)
        receipt = await self.request_text(self.card)
        self.assertIn("Всё подобрано", receipt)
        self.assertIn("1 810,00 ₽", receipt)
        self.assertNotIn("999,50", receipt)
        await self.document(["1 246,40", "123,45", "999,50"])
        summary = (await self.a.get("/api/orders")).json()[0]
        self.assertEqual(summary["estimatedTotalKopecks"], 181000)
        self.assertEqual(summary["totalKopecks"], 124640)
        self.assertEqual(summary["paymentStatus"], "unpaid")

    async def test_unknown_and_manual(self) -> None:
        """Не выдаёт нулевую цену и не приписывает новой ручной строке каталожную стоимость."""
        name = self.app.state.products["product-1"].clientName
        number = await self.create([{"productId": "product-10", "quantity": 9},
                                    {"clientName": name, "quantity": 7, "unit": "шт."}])
        url = "/api/orders/" + number
        quote = (await self.a.get(url)).json()["estimate"]
        self.assertEqual(quote["unpricedCount"], 2)
        self.assertIsNone(quote["totalKopecks"])
        self.assertNotIn("0,00 ₽", await self.request_text(url))

    async def test_legacy_prices(self) -> None:
        """Читает старый формат, исключает неоднозначные варианты и сохраняет исходную запись."""
        card = (await self.a.get(self.card)).json()
        for key in ("estimate", "created", "productIds"):
            card.pop(key)
        payload = json.dumps(card)
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE orders SET payload=? WHERE number=?", (payload, self.number))
        db.close()
        self.assertIn("Дата не указана", await self.request_text(self.card))
        self.assertEqual((await self.a.get(self.card)).json()["estimate"]["totalKopecks"], 181000)
        self.app.state.products["other"] = self.app.state.products["product-2"].model_copy()
        self.assertIsNone((await self.a.get(self.card)).json()["estimate"]["totalKopecks"])
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT payload FROM orders").fetchone()[0], payload)
        db.close()

    async def test_permissions(self) -> None:
        """Не разрешает выбор роли, конкурирующее назначение и чтение чужих документов."""
        b, other = await self.login("b"), await self.login("n")
        registration = {"email": "test@example.com", "password": self.secret,
                        "confirmation": self.secret, "role": "manager"}
        self.assertEqual((await b.post("/api/auth/register", json=registration)).status_code, 422)
        with self.assertRaises(sqlite3.IntegrityError):
            await storage.create_manager(self.db, "a@example.com", "unused")
        self.assertEqual((await self.a.get("/api/me")).json()["role"], "buyer")
        self.assertEqual((await self.m.get("/api/orders")).status_code, 403)
        for route in ("/api/manager/orders", self.work):
            self.assertEqual((await self.a.get(route)).status_code, 403)
            self.assertNotIn("a@example.com", (await self.m.get(route)).text)
        for method, suffix in (("POST", "start"), ("PUT", "draft"), ("POST", "invoice")):
            response = await self.a.request(method, self.work + "/" + suffix, json={})
            self.assertEqual(response.status_code, 403)
        prices = (await self.m.get("/api/products")).json()
        self.assertEqual(sum(p["unitPriceKopecks"] is not None for p in prices), 9)
        public = (await self.a.get("/api/products")).json()
        self.assertEqual([p["unitPriceKopecks"] for p in public], [p["unitPriceKopecks"] for p in prices])
        self.assertTrue(all("supplierName" not in p and "supplierSku" not in p for p in public))
        self.assertEqual((await self.m.post(self.work + "/start", json={"owner": "other"})).status_code, 422)
        await self.save(1, [PIPE], 409)
        results = await asyncio.gather(*(c.post(self.work + "/start", json={}) for c in (self.m, other)))
        self.assertEqual(sorted(r.status_code for r in results), [200, 404])
        if results[0].status_code != 200:
            self.m, other = other, self.m
        self.assertEqual((await other.get(self.work)).status_code, 404)
        self.assertEqual((await other.get("/api/manager/orders")).json(), [])
        self.assertEqual((await self.m.post(self.work + "/start", json={})).status_code, 409)
        await self.save(2, [PIPE])
        self.assertEqual(await self.publish(3), 200)
        self.assertEqual((await b.get("/api/orders")).json(), [])
        for suffix in ("", "/invoice", "/pdf"):
            self.assertEqual((await b.get(self.card + suffix)).status_code, 404)
        self.assertEqual((await other.post(self.work + "/invoice", json={"expectedVersion": 4})).status_code, 404)

    async def test_validation(self) -> None:
        """Отклоняет опасные значения и неполные заголовки до изменения черновика."""
        await self.m.post(self.work + "/start", json={})
        self.assertEqual(await self.publish(2), 422)
        for header, value, code in (("Origin", "https://example.org", 403),
                                    ("X-Buyer-Action", "0", 403), ("Content-Type", "text/plain", 415)):
            response = await self.m.put(self.work + "/draft", headers={header: value},
                                        json={"expectedVersion": 2, "offers": [PIPE]})
            self.assertEqual(response.status_code, code)
        for price in (True, -1, 0, 2.5, "100", 2**52):
            await self.save(2, [dict(PIPE, unitPriceKopecks=price)], 422)
        for row in ({"quantity": 2}, {"lineId": 3}, {"supplierName": "  "}, {"supplierName": "Я"*201}):
            await self.save(2, [PIPE | row], 422)
        await self.save(2, [PIPE, PIPE], 422)
        await self.save(2, [PIPE, dict(TEE, unitPriceKopecks=2**53-1)], 422)
        await self.save(2, [PIPE])
        await self.save(3, [])
        self.assertEqual(await self.publish(4), 422)
        self.assertIsNone((await self.a.get(self.card)).json()["invoice"])

    async def test_publication(self) -> None:
        """Черновик скрыт, сбой сохраняет первый счёт, повтор не заменяет второй."""
        self.assertFalse((await self.a.get(self.card)).json()["started"])
        await self.m.post(self.work + "/start", json={})
        await self.save(2, [PIPE])
        await self.save(2, [TEE], 409)
        card = (await self.a.get(self.card)).json()
        self.assertTrue(card["started"])
        self.assertIsNone(card["totalKopecks"])
        self.assertNotIn(PIPE["supplierName"], str(card))
        self.assertEqual((await self.a.get(self.card + "/invoice")).status_code, 404)
        self.assertEqual(await self.publish(3), 200)
        first = await self.document(["Труба ПВХ", "1 810,00", "Итого за 1 из 2"])
        self.assertEqual((await self.a.get(self.card)).json()["totalKopecks"], 181000)
        await self.save(4, [PIPE], 422)
        await self.save(4, [TEE])
        with patch("backend.processing.render_invoice", side_effect=RuntimeError("private-data")):
            self.assertEqual(await self.publish(5), 500)
        with patch("backend.processing.render_invoice", return_value=b"invalid"):
            self.assertEqual(await self.publish(5), 500)
        self.assertEqual(first, (await self.a.get(self.card + "/invoice")).content)
        self.assertEqual((await self.a.get(self.card)).json()["processedCount"], 1)
        results = await asyncio.gather(self.publish(5), self.publish(5))
        self.assertEqual(sorted(results), [200, 409])
        last = await self.document(["Итого за 2 из 2", "2 809,50", "Тройник", "Труба ПВХ"])
        self.assertNotEqual(first, last)
        self.assertEqual(await self.publish(5), 409)
        await self.boot()
        self.a = await self.login("a")
        self.assertEqual(last, (await self.a.get(self.card + "/invoice")).content)
        card = (await self.a.get(self.card)).json()
        self.assertTrue(card["partialBefore"])
        self.assertEqual((card["paymentStatus"], card["totalKopecks"]), ("unpaid", 280950))
        for private in ("private-data", PIPE["supplierName"], self.secret, "a@example.com"):
            self.assertNotIn(private, self.log.getvalue())

    async def test_many_rows(self) -> None:
        """Проверяет несколько страниц с кириллицей, спецсимволами и длинными строками."""
        name = "Клапан <тест> & " + "Я" * 170
        self.number = await self.create([{"clientName": name, "quantity": 1, "unit": "шт."}] * 50)
        self.card = "/api/orders/" + self.number
        self.work = "/api/manager/orders/" + self.number
        await self.m.post(self.work + "/start", json={})
        await self.save(2, [dict(PIPE, lineId=i, supplierName=name) for i in range(1, 51)])
        self.assertEqual(await self.publish(3), 200)
        request = await self.a.get(self.card + "/pdf")
        with pymupdf.open(stream=request.content, filetype="pdf") as pdf:
            self.assertGreater(len(pdf), 1)
            for page in pdf:
                self.assertIn("не является счётом", page.get_text())
            self.assertIn("Предварительная стоимость", pdf[-1].get_text())
        await self.document(["Клапан <тест> &", "Итого за 50 из 50", "45 250,00"], 3)
        self.assertFalse((await self.a.get(self.card)).json()["partialBefore"])


class MigrationTests(unittest.IsolatedAsyncioTestCase):
    """Проверяет повторяемую миграцию схемы 1 без замены старых записей."""

    async def test_upgrade(self) -> None:
        """Сравнивает номер, владельца, хеш, исходные данные и пустые новые поля."""
        storage.LOCAL.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=storage.LOCAL) as temp:
            path = Path(temp) / "legacy.db"
            with sqlite3.connect(path) as db:
                db.executescript("""
                    CREATE TABLE accounts(id TEXT PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT);
                    CREATE TABLE orders(number TEXT PRIMARY KEY, owner TEXT REFERENCES accounts(id), payload TEXT);
                    INSERT INTO accounts(id,email,password_hash) VALUES('one','legacy@example.com','hash');
                    INSERT INTO orders(number,owner,payload) VALUES('900001','one','{}');
                    PRAGMA user_version=1;
                """)
            db.close()
            await storage.initialize(path)
            await storage.initialize(path)
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (2,))
                self.assertEqual(db.execute("SELECT * FROM accounts").fetchone(),
                                 ("one", "legacy@example.com", "hash", "buyer"))
                self.assertEqual(db.execute("SELECT * FROM orders").fetchone(),
                                 ("900001", "one", "{}", None, 1, None, None, None))
            db.close()
