"""Интеграционные проверки HTTPX, временной базы и отдельных ключей Redis."""

import asyncio
import io
import json
import secrets
import time
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import aiosqlite
import httpx
import jwt
import pymupdf
from fastapi import Response

from backend import auth, storage
from backend.main import create_app
from backend.observability import enable_tracing
from backend.seed import prepare
from tests.buyers import attach_order


class ApiTests(unittest.IsolatedAsyncioTestCase):
    """Работает с изолированной базой и короткоживущими тестовыми ключами."""

    @classmethod
    def setUpClass(cls) -> None:
        """Подготавливает два случайных пароля только на срок тестирования."""
        storage.LOCAL.mkdir(exist_ok=True)
        cls.temp = TemporaryDirectory(dir=storage.LOCAL)
        cls.addClassCleanup(cls.temp.cleanup)
        cls.db = Path(cls.temp.name) / "users.db"
        cls.passwords = (secrets.token_urlsafe(24), secrets.token_urlsafe(24))
        asyncio.run(prepare(cls.db, *cls.passwords))
        enable_tracing()

    async def asyncSetUp(self) -> None:
        """Создаёт клиент с уникальным префиксом Redis и журналом в памяти."""
        self.settings = auth.Settings(secrets.token_hex(32), allow_local_http=True, database=self.db,
                                      namespace="buyer:test:" + uuid4().hex + ":")
        self.log = io.StringIO()
        self.enterContext(redirect_stdout(self.log))
        self.app = create_app(self.settings)
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url=self.settings.origin,
            headers={"Origin": self.settings.origin, "X-Buyer-Action": "1"},
        ))

    async def login(self, index: int = 0) -> str:
        """Устанавливает cookie выбранного учебного пользователя."""
        response = await self.client.post("/api/auth/login", json={
            "email": storage.DEMO_EMAILS[index], "password": self.passwords[index],
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), {"email", "role"})
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertTrue(0 < int(response.headers["x-session-expires"]) - time.time() <= auth.SESSION_LIFETIME)
        cookie = response.headers["set-cookie"].lower()
        for attribute in ("httponly", "samesite=strict", "path=/api"):
            self.assertIn(attribute, cookie)
        return response.cookies[auth.COOKIE]

    async def test_site_resources(self) -> None:
        """Проверяет явные списки ресурсов и отсутствие файлов прежнего интерфейса."""
        from tools.build_site import FRONTEND

        for path in ("/", "/index.html", "/?account=https://example.org"):
            redirect = await self.client.get(path)
            self.assertEqual(redirect.status_code, 307)
            self.assertEqual(redirect.headers["location"], "/account#catalog")
        page = await self.client.get("/account")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("data-mode", page.text)
        self.assertNotIn("unsafe-", page.headers["content-security-policy"])
        for name in set(FRONTEND) - {"index.html"}:
            self.assertEqual((await self.client.get("/" + name)).status_code, 200)
        for old in ("account/index.html", "app.js", "account/account.css", "account/account.js",
                    "account/editor.js", "account/catalog.js", "assets/mark.svg", "assets/parcel.svg",
                    "demo-invoice.js", "backend/manager.py", "README.md", "materials/brief.md"):
            self.assertEqual((await self.client.get("/" + old)).status_code, 404)

    async def test_register(self) -> None:
        """Сверяет повторную регистрацию, неизменность пароля и пустые права."""
        email = "check@example.com"
        password = secrets.token_hex(12)
        wrong = await self.client.post("/api/auth/register", json={
            "email": email, "password": password, "confirmation": password + " ",
        })
        self.assertEqual(wrong.status_code, 422)
        self.assertIsNone(await storage.lookup(self.db, email))
        for secret in (password, secrets.token_hex(12)):
            response = await self.client.post("/api/auth/register", json={
                "email": email, "password": secret, "confirmation": secret,
            })
            self.assertEqual(response.status_code, 202)
        profile = await storage.lookup(self.db, email)
        self.assertTrue(profile.password_hash.startswith("$argon2id$"))
        result = await self.client.post("/api/auth/login", json={"email": email, "password": password})
        self.assertEqual(result.status_code, 200)
        self.assertEqual((await self.client.get("/api/orders")).json(), [])
        self.assertEqual((await self.client.get("/api/orders/900001")).status_code, 404)

    async def test_health_and_missing_storage(self) -> None:
        """Проверяет отказ и восстановление SQLite только на временном файле."""
        self.assertEqual((await self.client.get("/health/ready")).status_code, 200)
        hidden = self.db.with_suffix(".hidden")
        self.db.rename(hidden)
        try:
            result = await self.client.get("/health/ready")
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result.json(), {"sqlite": False, "redis": True})
            self.assertEqual((await self.client.get("/health/live")).status_code, 200)
        finally:
            hidden.rename(self.db)
        self.assertEqual((await self.client.get("/health/ready")).status_code, 200)

    async def test_cookie_policy(self) -> None:
        """Проверяет привязку HTTP к loopback и атрибут Secure в режиме HTTPS."""
        with self.assertRaises(ValueError):
            replace(self.settings, origin="http://example.com:8053")
        with self.assertRaises(ValueError):
            replace(self.settings, allow_local_http=False)
        settings = replace(self.settings, origin="https://127.0.0.1:8053", allow_local_http=False)
        response = Response()
        await auth.issue(response, settings, self.app.state.redis, uuid4().hex)
        cookies = response.headers.getlist("set-cookie")
        self.assertEqual(len(cookies), 2)
        for cookie in cookies:
            for flag in ("secure", "httponly", "samesite=strict"):
                self.assertTrue(flag in cookie.lower())
        self.assertTrue("Path=/api;" in cookies[0] and "Max-Age=43200;" in cookies[0])
        self.assertTrue("Path=/api/auth;" in cookies[1] and "Max-Age=604800;" in cookies[1])

    async def test_invalid_credentials(self) -> None:
        """Сравнивает ответы для неверного пароля и отсутствующего профиля."""
        errors = []
        for email in (storage.DEMO_EMAILS[0], "unknown@example.com"):
            response = await self.client.post("/api/auth/login", json={
                "email": email, "password": secrets.token_hex(16),
            })
            self.assertEqual(response.status_code, 401)
            errors.append(response.json())
        self.assertEqual(*errors)

    async def test_access(self) -> None:
        """Разрешает доступ к отдельному образцу и исключает выдачу чужого PDF."""
        for path in ("me", "orders", "orders/900001", "orders/900001/invoice"):
            self.assertEqual((await self.client.get("/api/" + path)).status_code, 401)
        await self.login()
        self.assertEqual((await self.client.get("/api/orders")).json(), [{
            "estimatedTotalKopecks": 13178600, "unpricedCount": 1, "paymentStatus": "unpaid",
            "created": None, "started": True, "assigned": False, "invoiceNumber": "DEMO-900001",
            "number": "900001", "processedCount": 9, "totalCount": 10, "totalKopecks": 13178600,
            "preview": [
                {"clientName": "Труба НПВХ для наружной канализации SN4 Ду110, 3 м", "quantity": 8, "unit": "шт."},
                {"clientName": "Труба НПВХ SN4 Ду110, 2 м", "quantity": 32, "unit": "шт."},
            ],
        }])
        order = (await self.client.get("/api/orders/900001")).json()
        invoice = await self.client.get(order["invoice"]["url"])
        self.assertEqual(invoice.headers["cache-control"], "no-store")
        self.assertEqual(invoice.headers["content-type"], "application/pdf")
        with pymupdf.open(stream=invoice.content, filetype="pdf") as document:
            text = document[0].get_text()
            for value in ["Учебный счёт. Не для оплаты", "DEMO-900001", "131 786,00", "Учебный покупатель 1"]:
                self.assertIn(value, text)
        for path in ("/materials/invoice-900001.pdf", "/.env", "/.local/private/invoice-900001.pdf"):
            self.assertEqual((await self.client.get(path)).status_code, 404)
        await self.login(1)
        self.assertEqual((await self.client.get("/api/orders")).json(), [])
        for suffix in ("", "/invoice"):
            other = await self.client.get("/api/orders/900001" + suffix)
            missing = await self.client.get("/api/orders/700012" + suffix)
            self.assertEqual((other.status_code, other.json()), (404, missing.json()))
            self.assertEqual(missing.status_code, 404)

    async def test_save_order(self) -> None:
        """Проверяет сохранение, владельца, пустой счёт и отсутствие товара в логах."""
        row = {"clientName": "  Труба-контроль  ", "unit": " шт. ", "quantity": 8}
        body = {"items": [row, {"clientName": "Муфта", "unit": "шт.", "quantity": 2}]}
        self.assertEqual((await self.client.post("/api/orders", json=body)).status_code, 401)
        email = "creator@example.com"
        data = {"email": email, "password": secrets.token_hex(16)}
        await self.client.post("/api/auth/register", json={**data, "confirmation": data["password"]})
        await self.client.post("/api/auth/login", json=data)
        for key, value, code in (("Origin", "https://example.org", 403), ("X-Buyer-Action", "", 403),
                                 ("Content-Type", "text/plain", 415)):
            denied = await self.client.post("/api/orders", json=body, headers={key: value})
            self.assertEqual(denied.status_code, code)
        self.assertEqual((await self.client.get("/api/orders")).json(), [])
        saved = await self.client.post("/api/orders", json=body)
        self.assertEqual(saved.status_code, 201)
        self.assertEqual(saved.headers["cache-control"], "no-store")
        number = saved.json()["number"]
        self.assertNotIn(number, {"853933", "900001"})
        url = "/api/orders/" + number
        self.assertEqual(saved.json(), {
            "number": number, "totalCount": 2, "processedCount": 0, "totalKopecks": None,
        })
        summaries = (await self.client.get("/api/orders")).json()
        self.assertTrue(summaries[0]["created"])
        self.assertEqual(summaries, [{
            "estimatedTotalKopecks": None, "unpricedCount": 2, "paymentStatus": None,
            "created": summaries[0]["created"], "started": False, "assigned": False, "invoiceNumber": None,
            **saved.json(), "preview": [
                {"clientName": "Труба-контроль", "quantity": 8, "unit": "шт."},
                {"clientName": "Муфта", "quantity": 2, "unit": "шт."},
            ],
        }])
        card = (await self.client.get(url)).json()
        for key in ("invoice", "payer", "paymentStatus", "totalKopecks"):
            self.assertIsNone(card[key])
        self.assertEqual(card["items"][0]["clientName"], "Труба-контроль")
        self.assertEqual(card["items"][0]["unit"], "шт.")
        for item in card["items"]:
            self.assertEqual(item["status"], "pending")
            for field in ("unitPriceKopecks", "lineTotalKopecks", "supplierName", "supplierSku", "shippingEta"):
                self.assertIsNone(item[field])
        self.assertEqual((await self.client.get(url + "/invoice")).status_code, 404)
        await self.client.post("/api/auth/logout", json={})
        await self.login()
        self.assertNotIn(number, (await self.client.get("/api/orders")).text)
        self.assertEqual((await self.client.get(url)).status_code, 404)
        self.assertEqual((await self.client.get(url + "/invoice")).status_code, 404)
        self.assertEqual((await self.client.get("/api/orders/900001/invoice")).status_code, 200)
        await self.client.post("/api/auth/logout", json={})
        for suffix in ("", "/invoice"):
            self.assertEqual((await self.client.get(url + suffix)).status_code, 401)
        self.assertFalse(any("Труба-контроль" in str(json.loads(line)) for line in self.log.getvalue().splitlines()))

    async def test_guest_catalog(self) -> None:
        """Гость видит ассортимент покупателя без доступа к контактам, личным данным и записи."""
        items = (await self.client.get("/api/catalog")).json()
        self.assertEqual(len(items), 10)
        self.assertTrue(all("supplierSku" not in row and "supplierName" not in row for row in items))
        for path in ("orders", "orders/900001/invoice", "manager/orders", "products", "me"):
            self.assertEqual((await self.client.get("/api/" + path)).status_code, 401)
        body = {"items": [{"productId": "product-1", "quantity": 1}]}
        self.assertEqual((await self.client.post("/api/orders", json=body)).status_code, 401)
        await self.login()
        self.assertEqual((await self.client.get("/api/products")).json(), items)

    async def test_catalog(self) -> None:
        """Проверяет источник размеров, закрытый доступ, разбор ключей и снимок заказа."""
        self.assertEqual((await self.client.get("/api/products")).status_code, 401)
        data = {"email": "catalog@example.com", "password": secrets.token_hex(16)}
        await self.client.post("/api/auth/register", json={**data, "confirmation": data["password"]})
        await self.client.post("/api/auth/login", json=data)
        response = await self.client.get("/api/products")
        self.assertEqual(response.headers["cache-control"], "no-store")
        products = response.json()
        original = json.loads((storage.ROOT / "docs/materials/order.json").read_bytes())
        sizes = [("Трубы", "110", 3, None), ("Трубы", "110", 2, None),
                 ("Отводы", "110", None, 45), ("Отводы", "110", None, 87),
                 ("Тройники", "110", None, 45), ("Муфты", "110", None, None),
                 ("Заглушки", "110", None, None), ("Трубы", "160", 3, None),
                 ("Клапаны", "110", None, None), ("Тройники", "160/110", None, 45)]
        for item, product, size in zip(original["items"], products, sizes, strict=True):
            category, diameter, length, angle = size
            self.assertEqual(product, {
                "sourceItemId": item["id"], "productId": f"product-{item['id']}", "clientName": item["clientName"], "unit": item["unit"],
                "category": category, "diameter": "DN " + diameter, "length": length, "angle": angle,
                "onRequest": item["id"] == 10, "unitPriceKopecks": item["unitPriceKopecks"],
            })

        chosen = {"productId": products[1]["productId"], "quantity": 2}
        for invalid in ({"productId": "product-999"}, {"productId": 2}, {"quantity": False},
                        {"quantity": 0}, {"quantity": 1_000_001}, {"quantity": 2.1},
                        {"clientName": "подмена", "unit": "м"}, {"unitPriceKopecks": 200}, {}):
            denied = await self.client.post("/api/orders", json={"items": [{**chosen, **invalid}] if invalid else [chosen, chosen]})
            self.assertEqual(denied.status_code, 422)
        self.assertEqual((await self.client.get("/api/orders")).json(), [])
        manual = {"clientName": "Труба без размера", "quantity": 1, "unit": "м"}
        response = await self.client.post("/api/orders", json={"items": [chosen, manual]})
        self.assertEqual(response.status_code, 201)
        url = "/api/orders/" + response.json()["number"]
        card = (await self.client.get(url)).json()
        for field in ("invoice", "payer", "paymentStatus", "totalKopecks"):
            self.assertIsNone(card[field])
        self.assertEqual(card["items"][0]["clientName"], products[1]["clientName"])
        self.assertEqual(card["items"][0]["quantity"], 2)
        self.assertEqual(card["items"][0]["unit"], products[1]["unit"])
        self.assertEqual(card["items"][1]["clientName"], manual["clientName"])
        self.assertEqual(card["processedCount"], 0)
        await self.login(1)
        self.assertEqual((await self.client.get(url)).status_code, 404)

    async def test_invalid_order(self) -> None:
        """Отклоняет пустые строки, неверные типы, подмену владельца и полей поставщика."""
        await self.login()
        row = {"clientName": "Труба", "unit": "м", "quantity": 1}
        body = {"items": [row]}
        invalid = [{}, {"items": []}, {"items": [row] * 51}]
        for key in ("owner", "number", "invoice", "payer", "paymentStatus", "totalKopecks", "status"):
            invalid.append({**body, key: "подмена"})
        for key, values in (
            ("clientName", ["  ", "т" * 201]), ("unit", [" ", "м" * 21]),
            ("quantity", [0, -1, 1.3, True, "9", 1_000_001]), ("supplierName", ["поставщик"]),
            ("status", ["matched"]), ("unitPriceKopecks", [1]), ("id", [2]),
        ):
            invalid.extend({"items": [row, {**row, key: value}]} for value in values)
        before = (await self.client.get("/api/orders")).json()
        for payload in invalid:
            response = await self.client.post("/api/orders", json=payload)
            self.assertEqual(response.status_code, 422)
            self.assertNotIn("подмена", response.text)
        self.assertEqual((await self.client.get("/api/orders")).json(), before)

    async def test_concurrent_creation(self) -> None:
        """Проверяет уникальные номера при одновременных запросах к одному файлу SQLite."""
        data = {"email": "concurrent@example.com", "password": secrets.token_hex(16)}
        await self.client.post("/api/auth/register", json={**data, "confirmation": data["password"]})
        await self.client.post("/api/auth/login", json=data)
        body = {"items": [{"clientName": "Труба", "unit": "шт.", "quantity": 2}]}
        results = await asyncio.gather(*(self.client.post("/api/orders", json=body) for _ in range(4)))
        self.assertTrue(all(response.status_code == 201 for response in results))
        numbers = {response.json()["number"] for response in results}
        self.assertEqual(len(numbers), 4)
        self.assertEqual({row["number"] for row in (await self.client.get("/api/orders")).json()}, numbers)
        await self.client.post("/api/auth/logout", json={})

    async def test_token_and_logout(self) -> None:
        """Проверяет активность, срок, привязку, отзыв и повторное предъявление."""
        token = await self.login()
        claims = jwt.decode(token, self.settings.secret, algorithms=[auth.ALGORITHM], audience=auth.AUDIENCE)
        self.assertEqual(set(claims), {"iss", "aud", "iat", "exp", "sub", "jti", "sid"})
        current = await self.client.get("/api/auth/session")
        self.assertEqual(int(current.headers["x-access-expires"]), claims["exp"])
        self.assertEqual(int(current.headers["x-session-expires"]) - claims["iat"], 604800)
        self.assertEqual(claims["exp"] - claims["iat"], 43200)
        redis = self.app.state.redis
        key = auth.session_key(self.settings, claims["sid"])
        self.assertTrue(604790 < await redis.ttl(key) <= auth.SESSION_LIFETIME)
        for change in ({"exp": int(time.time()) - 1}, {"iss": "elsewhere"}, {"aud": "other"},
                       {"sub": uuid4().hex}, {"sid": uuid4().hex}, {"jti": uuid4().hex}):
            invalid = jwt.encode({**claims, **change}, self.settings.secret, algorithm=auth.ALGORITHM)
            response = await self.client.get("/api/me", headers={"cookie": f"{auth.COOKIE}={invalid}"})
            self.assertEqual(response.status_code, 401)
        response = await self.client.post("/api/auth/logout", json={})
        self.assertEqual(response.status_code, 200)
        self.assertTrue("max-age=0" in response.headers["set-cookie"].lower())
        self.assertFalse(await redis.exists(key))
        old = await self.client.get("/api/me", headers={"cookie": f"{auth.COOKIE}={token}"})
        self.assertEqual(old.status_code, 401)

    async def test_refresh_rotation(self) -> None:
        """Проверяет восстановление без JWT, одноразовость и отзыв без активного доступа."""
        token = await self.login()
        previous = self.client.cookies[auth.REFRESH_COOKIE]
        before = await self.client.get("/api/auth/session")
        path = "/api/auth/refresh"
        self.assertEqual((await self.client.post(path, json={}, headers={"Origin": "https://example.com"})).status_code, 403)
        self.assertEqual((await self.client.post(path, json={}, headers={"X-Buyer-Action": ""})).status_code, 403)
        self.assertEqual((await self.client.post(path, content=b"{}")).status_code, 415)
        self.client.cookies.delete(auth.COOKIE)
        self.assertEqual((await self.client.get("/api/orders")).status_code, 401)
        cold = await self.client.get("/api/auth/session")
        self.assertIsNone(cold.json())
        self.assertEqual(cold.headers["X-Refresh-Available"], "1")
        result = await self.client.post(path, json={})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), before.json())
        self.assertEqual(result.headers["X-Session-Expires"], before.headers["X-Session-Expires"])
        current = self.client.cookies[auth.REFRESH_COOKIE]
        self.assertTrue(previous != current and self.client.cookies[auth.COOKIE] != token)
        self.assertEqual((await self.client.get("/api/orders")).status_code, 200)
        stale = await self.client.get("/api/me", headers={"cookie": f"{auth.COOKIE}={token}"})
        self.assertEqual(stale.status_code, 401)
        replay = await self.client.post(path, json={}, headers={"cookie": f"{auth.REFRESH_COOKIE}={previous}"})
        self.assertEqual(replay.status_code, 401)
        self.assertFalse("set-cookie" in replay.headers)
        self.client.cookies.delete(auth.COOKIE)
        logout = await self.client.post("/api/auth/logout", json={})
        self.assertEqual(logout.status_code, 200)
        self.assertEqual(len(logout.headers.get_list("set-cookie")), 2)
        self.assertFalse(self.client.cookies)
        revoked = await self.client.post(path, json={}, headers={"cookie": f"{auth.REFRESH_COOKIE}={current}"})
        self.assertEqual(revoked.status_code, 401)
        for secret in (token, previous, current):
            self.assertFalse(secret in self.log.getvalue())

    async def test_absolute_deadline(self) -> None:
        """Проверяет последний неполный интервал и запрет продления после семи суток."""
        await self.login()
        initial = await self.client.get("/api/auth/session")
        end = int(initial.headers["X-Session-Expires"])
        sid = self.client.cookies[auth.REFRESH_COOKIE].split(".")[0]
        key = auth.session_key(self.settings, sid)
        redis = self.app.state.redis
        self.assertEqual(await redis.expiretime(key), end)
        self.assertFalse(self.client.cookies[auth.REFRESH_COOKIE] in await redis.get(key))
        # Подменяем время только в модуле авторизации без изменения системных часов и Redis.
        with patch("backend.auth.time") as clock:
            for interval in range(1, 14):
                now = end - 604800 + interval * 43200
                clock.time.return_value = now
                step = await self.client.post("/api/auth/refresh", json={})
                self.assertEqual(step.status_code, 200)
                self.assertEqual(int(step.headers["X-Access-Expires"]), now + 43200)
                self.assertEqual(int(step.headers["X-Session-Expires"]), end)
            clock.time.return_value = end - 75
            result = await self.client.post("/api/auth/refresh", json={})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(int(result.headers["X-Access-Expires"]), end)
            self.assertEqual(int(result.headers["X-Session-Expires"]), end)
            for cookie in result.headers.get_list("set-cookie"):
                self.assertIn("Max-Age=75", cookie)
            self.assertEqual(await redis.expiretime(key), end)
            clock.time.return_value = end
            expired = await self.client.post("/api/auth/refresh", json={})
            self.assertEqual(expired.status_code, 401)
            self.assertFalse("set-cookie" in expired.headers)

    async def test_independent_logins(self) -> None:
        """Выход на одном устройстве не прекращает доступ на другом."""
        await self.login()
        refresh = self.client.cookies[auth.REFRESH_COOKIE]
        self.client.cookies.clear()
        await self.login()
        await self.client.post("/api/auth/logout", json={})
        self.assertEqual((await self.client.post("/api/auth/refresh", json={})).status_code, 401)
        resumed = await self.client.post("/api/auth/refresh", json={},
                                         headers={"cookie": f"{auth.REFRESH_COOKIE}={refresh}"})
        self.assertEqual(resumed.status_code, 200)
        self.assertEqual((await self.client.get("/api/orders")).status_code, 200)
        await self.client.post("/api/auth/logout", json={})

    async def test_previous_release(self) -> None:
        """Старый сеанс сохраняет исходный срок и не получает право обновления."""
        user = await storage.lookup(self.db, storage.DEMO_EMAILS[0])
        now = int(time.time())
        token_id = uuid4().hex
        legacy = jwt.encode({"sub": user.id, "jti": token_id, "iss": auth.ISSUER, "aud": auth.AUDIENCE,
                             "iat": now, "exp": now + 900}, self.settings.secret, algorithm=auth.ALGORITHM)
        await self.app.state.redis.set(auth.session_key(self.settings, token_id), user.id, ex=900)
        headers = {"cookie": f"{auth.COOKIE}={legacy}"}
        session = await self.client.get("/api/auth/session", headers=headers)
        self.assertEqual(session.json()["email"], storage.DEMO_EMAILS[0])
        self.assertEqual(int(session.headers["X-Session-Expires"]), now + 900)
        self.assertEqual((await self.client.post("/api/auth/refresh", json={}, headers=headers)).status_code, 401)
        self.assertEqual((await self.client.post("/api/auth/logout", json={}, headers=headers)).status_code, 200)

    async def test_simultaneous_refresh(self) -> None:
        """Два запроса с одной cookie не могут независимо получить новый доступ."""
        await self.login()
        cookie = f"{auth.REFRESH_COOKIE}={self.client.cookies[auth.REFRESH_COOKIE]}"
        results = await asyncio.gather(*(
            self.client.post("/api/auth/refresh", json={}, headers={"cookie": cookie}) for _ in range(2)
        ))
        self.assertEqual(sorted(r.status_code for r in results), [200, 401])
        self.assertEqual((await self.client.get("/api/me")).status_code, 200)
        await self.client.post("/api/auth/logout", json={})

    async def test_origin_and_limits(self) -> None:
        """Отклоняет посторонний сайт, запрос без защиты и чрезмерные попытки."""
        for headers, expected in [
            ({"origin": "https://example.org"}, 403), ({"X-Buyer-Action": ""}, 403),
            ({"content-type": "text/plain"}, 415),
        ]:
            result = await self.client.post("/api/auth/login", headers=headers, json={})
            self.assertEqual(result.status_code, expected)
        for _ in range(auth.ATTEMPTS):
            result = await self.client.post("/api/auth/register", json={
                "email": "invalid", "password": "short", "confirmation": "other",
            })
            self.assertEqual(result.status_code, 422)
        self.assertEqual((await self.client.post("/api/auth/login", json={})).status_code, 429)

    async def test_logs_and_spans(self) -> None:
        """Ищет утечки контрольных значений и проверяет родительские связи трассы."""
        marker = "private-control-value"
        invalid = await self.client.post("/api/auth/register", json={
            "email": marker, "password": self.passwords[0], "confirmation": marker,
        })
        self.assertEqual(invalid.status_code, 422)
        self.assertNotIn(marker, invalid.text)
        token = await self.login()
        result = await self.client.get("/api/orders/900001/invoice?value=" + marker,
                                       headers={"Authorization": marker})
        self.assertEqual(result.status_code, 200)
        logs = self.log.getvalue()
        for value in (token, *self.passwords, *storage.DEMO_EMAILS, marker, "127.0.0.1", self.settings.secret):
            self.assertFalse(value in logs)
        events = [json.loads(line) for line in logs.splitlines()]
        records = [event for event in events if event["request_id"] == result.headers["x-request-id"]]
        self.assertEqual(len({event["trace_id"] for event in records}), 1)
        spans = {event["operation"]: event for event in records if event["event"] == "span"}
        for name in ("redis.session", "sqlite.order", "pdf.send"):
            self.assertEqual(spans[name]["parent"], spans["http.handle"]["span_id"])
            self.assertGreater(spans[name]["duration_ms"], 0)
        self.assertEqual(spans["http.handle"]["parent"], spans["http.request"]["span_id"])
        self.assertIn("/api/orders/{number}/invoice", [r.get("route") for r in records])

    async def test_damaged_storage(self) -> None:
        """Различает повреждённый серверный снимок и ошибку входных данных."""
        await self.login()
        marker = "private-storage-control"
        async with aiosqlite.connect(self.db) as db:
            previous = (await db.execute_fetchall("SELECT payload FROM orders"))[0][0]
            try:
                await db.execute("UPDATE orders SET payload = ?", (marker,))
                await db.commit()
                result = await self.client.get("/api/orders/900001")
                self.assertEqual(result.status_code, 500)
                self.assertNotIn(marker, result.text + self.log.getvalue())
                self.assertEqual((await self.client.get("/api/orders")).status_code, 500)
                self.assertIn("ValidationError", self.log.getvalue())
            finally:
                await db.execute("UPDATE orders SET payload = ?", (previous,))
                await db.commit()


class OwnerTests(unittest.IsolatedAsyncioTestCase):
    """Три клиента с независимыми cookie обращаются к одной тестовой базе."""

    async def test_three_owners(self) -> None:
        """Сверяет списки, реквизиты и оба PDF, проверяет изоляцию после выхода."""
        storage.LOCAL.mkdir(exist_ok=True)
        self.enterContext(redirect_stdout(io.StringIO()))
        folder = self.enterContext(TemporaryDirectory(dir=storage.LOCAL))
        database = Path(folder) / "isolated.db"
        settings = auth.Settings(secrets.token_hex(32), allow_local_http=True, database=database,
                                 namespace="buyer:test:" + uuid4().hex + ":")
        app = create_app(settings)
        await self.enterAsyncContext(app.router.lifespan_context(app))
        clients = []
        for index in (1, 2, 3):
            client = await self.enterAsyncContext(httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=settings.origin,
                headers={"Origin": settings.origin, "X-Buyer-Action": "1"},
            ))
            clients.append(client)
            credentials = {"email": f"user{index}@example.com", "password": secrets.token_hex(16)}
            registration = {**credentials, "confirmation": credentials["password"]}
            self.assertEqual((await client.post("/api/auth/register", json=registration)).status_code, 202)
            if index < 3:
                await attach_order(database, credentials["email"], f"90000{index}", index)
            self.assertEqual((await client.post("/api/auth/login", json=credentials)).status_code, 200)

        for index, client in enumerate(clients, start=1):
            summaries = (await client.get("/api/orders")).json()
            self.assertEqual([row["number"] for row in summaries], [f"90000{index}"] if index < 3 else [])
            for owner, total in [(1, "131 786,00"), (2, "117 520,00")]:
                url = f"/api/orders/90000{owner}"
                card = await client.get(url)
                document = await client.get(url + "/invoice")
                if owner != index:
                    self.assertEqual((card.status_code, document.status_code), (404, 404))
                    continue
                self.assertEqual((card.status_code, document.status_code), (200, 200))
                payer = card.json()["payer"]
                self.assertEqual(payer["email"], f"user{index}@example.com")
                self.assertEqual((payer["inn"], payer["kpp"]), (str(owner).zfill(10), str(owner).zfill(9)))
                self.assertEqual(payer["address"], f"Учебный адрес, дом {owner}")
                self.assertEqual(card.json()["totalKopecks"], summaries[0]["totalKopecks"])
                with pymupdf.open(stream=document.content, filetype="pdf") as pdf:
                    content = pdf[0].get_text()
                    self.assertIn(f"DEMO-90000{index}", content)
                    self.assertIn(f"Учебный покупатель {index}", content)
                    self.assertIn(total, content)
                    self.assertNotIn(f"DEMO-90000{3 - index}", content)
        for index, client in enumerate(clients):
            self.assertEqual((await client.get("/api/me")).status_code, 200)
            self.assertEqual((await client.post("/api/auth/logout", json={})).status_code, 200)
            self.assertEqual((await client.get("/api/orders")).status_code, 401)
