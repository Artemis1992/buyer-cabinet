"""Проверки обоих режимов в настоящем браузере с отдельными сервисами."""

import asyncio
import hashlib
import json
import os
import secrets
import socket
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pymupdf
import uvicorn
from playwright.sync_api import ConsoleMessage, Page, Route, expect, sync_playwright

from backend import auth, storage
from backend.main import PUBLIC, create_app
from backend.seed import prepare
from tests.buyers import attach_order
from tools.build_site import CATALOG_PATH, FRONTEND


class BrowserCase(unittest.TestCase):
    """Запускает браузер на класс и отдельный контекст на каждый тест."""

    @classmethod
    def setUpClass(cls) -> None:
        """Выбирает Firefox Playwright либо указанный канал Chromium."""
        engine = cls.enterClassContext(sync_playwright())
        channel = os.getenv("BUYER_BROWSER", "msedge")
        cls.browser = engine.firefox.launch() if channel == "firefox" else engine.chromium.launch(channel=channel)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self) -> None:
        """Регистрирует ошибки страницы, не записывая их содержимое."""
        context = self.browser.new_context(viewport={"width": 1440, "height": 960})
        self.addCleanup(context.close)
        self.page = context.new_page()
        self.errors = []
        self.addCleanup(self.assertFalse, self.errors)
        self.page.on("pageerror", lambda _: self.errors.append("javascript"))
        self.expected_failures = set()
        self.page.on("console", self.check_console)
        self.page.set_default_timeout(4500)

    def check_console(self, message: ConsoleMessage) -> None:
        """Разрешает только ожидаемые сообщения браузера о смоделированных отказах."""
        if message.type != "error":
            return
        if message.text.startswith("Failed to load resource:"):
            for code in self.expected_failures:
                if f"status of {code}" in message.text:
                    return
        self.errors.append("console")

    def check_widths(self, page: Page) -> None:
        """Проверяет, помещаются ли форма, сводки, шкала и карточки в область просмотра."""
        for width in (320, 360, 390, 768, 1024, 1440):
            with self.subTest(width=width):
                page.set_viewport_size({"width": width, "height": 950})
                self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)
                overflow = page.evaluate("""() => [...document.querySelectorAll(
                    'tbody td, tbody th, button, .meter li, .payer, .amount, input, .registry-row, .edit-line'
                )].filter(n => n.clientWidth && n.scrollWidth > n.clientWidth + 1)
                .map(n=>n.nodeName+'.'+n.className)""")
                self.assertEqual(overflow, [])
                self.assertTrue(page.evaluate("""() => [...document.querySelectorAll("button")].every(
                    b => !b.clientWidth || b.innerText.trim() || b.getAttribute("aria-label"))"""))


class RegistrationTests(BrowserCase):
    """Проверяет заголовки настоящего браузера без запуска сервера и записи профилей."""

    origin = "https://buyer.example"

    def respond(self, route: Route) -> None:
        """Отдаёт файлы кабинета с политикой страницы и имитирует только ответы API."""
        path = route.request.url.removeprefix(self.origin + "/")
        if path == "account":
            route.fulfill(path=PUBLIC / "index.html", headers={"Referrer-Policy": "no-referrer"})
        elif path in FRONTEND:
            route.fulfill(path=PUBLIC / path)
        elif path == "api/auth/session":
            route.fulfill(body="null", content_type="application/json")
        elif path == "api/auth/register":
            route.fulfill(status=202, json={"detail": "Войдите со своим паролем."})
        elif path == "api/auth/login":
            route.fulfill(status=403, json={})
        else:
            route.abort()

    def submit(self, action: str) -> None:
        """Сверяет реальный источник запроса без чтения тела формы."""
        with self.page.expect_response(self.origin + "/api/auth/" + action) as result:
            self.page.click("#credentials button")
        request = result.value.request
        self.assertEqual(request.header_value("origin"), self.origin)
        self.assertEqual(request.header_value("x-buyer-action"), "1")
        self.assertIn(request.header_value("referer"), (None, self.origin + "/"))

    def test_registration_link(self) -> None:
        """Открывает ссылку повторно, проходит обе формы и проверяет подсказку при отказе."""
        self.expected_failures = {403}
        page = self.page
        page.set_default_timeout(30000)
        # При первом запуске Firefox загрузка процесса вкладки может занять больше минуты.
        page.set_default_navigation_timeout(120000)
        page.route("**/*", self.respond)
        page.goto(self.origin + "/account#register", wait_until="domcontentloaded")
        expect(page.locator("h1")).to_have_text("Регистрация")
        page.reload()
        password = secrets.token_urlsafe(18)
        page.fill("[name=email]", "visitor@example.com")
        page.fill("[name=password]", password)
        page.fill("[name=confirmation]", password)
        self.submit("register")
        expect(page.locator("h1")).to_have_text("Вход в кабинет")
        expect(page.locator("[name=email]")).to_have_value("visitor@example.com")
        expect(page.locator("[name=password]")).to_have_value("")
        page.fill("[name=password]", password)
        self.submit("login")
        expect(page.locator("#notice")).to_contain_text("Не удалось подтвердить адрес сайта")
        expect(page.locator("[name=password]")).to_have_value("")
        page.click("[data-act=register]")
        expect(page).to_have_url(self.origin + "/account#register")
        page.click("[data-act=login]")
        expect(page).to_have_url(self.origin + "/account")


class LocalServer(BrowserCase):
    """Проходит локальный путь от формы до очистки данных при выходе."""

    @classmethod
    def setUpClass(cls) -> None:
        """Поднимает Uvicorn на свободном порту с временной базой."""
        storage.LOCAL.mkdir(exist_ok=True)
        root = Path(cls.enterClassContext(TemporaryDirectory(dir=storage.LOCAL)))
        cls.password = secrets.token_hex(16)
        cls.second = secrets.token_hex(16)
        cls.multi = secrets.token_hex(16)
        database = root / "test.sqlite3"
        asyncio.run(prepare(database, cls.password, cls.second))
        asyncio.run(attach_order(database, storage.DEMO_EMAILS[1], "900002", 2))
        asyncio.run(storage.register(database, "multi@example.com", auth.PASSWORDS.hash(cls.multi)))
        asyncio.run(attach_order(database, "multi@example.com", "900003", 3))
        asyncio.run(attach_order(database, "multi@example.com", "900004", 3))
        cls.employee = secrets.token_hex(18)
        asyncio.run(storage.create_manager(database, "manager@example.com", auth.PASSWORDS.hash(cls.employee)))
        # Синхронный Playwright открывает свой цикл событий в этом потоке.
        super().setUpClass()
        sock = cls.enterClassContext(socket.socket())
        sock.bind(("127.0.0.1", 0))
        cls.origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        settings = auth.Settings(secrets.token_hex(32), cls.origin, True, database,
                                 namespace="buyer:browser:" + uuid4().hex + ":")
        config = uvicorn.Config(create_app(settings), access_log=False, log_level="critical", ws="none")
        cls.server = uvicorn.Server(config)
        thread = threading.Thread(target=cls.server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 10)
        cls.addClassCleanup(setattr, cls.server, "should_exit", True)
        for _ in range(150):
            if cls.server.started:
                return
            time.sleep(0.1)
        raise RuntimeError("Тестовый сервер не запущен")

    def credentials(self, page: Page, email: str, password: str) -> None:
        """Заполняет два общих поля формы."""
        page.fill("[name=email]", email)
        page.fill("[name=password]", password)


    def sign_in(self, page: Page, email: str, password: str) -> None:
        """Вводит данные и дожидается ответа о профиле."""
        self.credentials(page, email, password)
        page.click("#credentials button")
        expect(page.locator("#profileMenu p")).to_have_text(email)

    def new_buyer(self, nick: str) -> None:
        """Регистрирует нового покупателя с формы входа."""
        page = self.page
        page.goto(self.origin + "/account")
        self.act(page, "register")
        email = nick + "@example.com"
        self.credentials(page, email, self.password)
        page.fill("[name=confirmation]", self.password)
        page.click("#credentials button")
        expect(page.locator("#notice")).to_contain_text("Войдите")
        self.sign_in(page, email, self.password)
        expect(page.locator(".registry-count")).to_have_text("Всего 0")

    def act(self, page: Page, action: str, area: str = "") -> None:
        """Нажимает видимую кнопку в выбранной области."""
        page.locator(f'{area} [data-act="{action}"]:visible'.strip()).first.click()

    def exit_profile(self, page: Page) -> None:
        """Выходит через меню учётной записи."""
        self.act(page, "profile")
        self.act(page, "logout")
        expect(page.locator("#notice")).to_contain_text("Вы вышли")

    def open_card(self, page: Page, number: str) -> None:
        """Открывает именно выбранную заявку."""
        self.act(page, "order:" + number, ".registry-row")
        expect(page.locator("h1")).to_contain_text(number)

    def separate(self, nick: str, password: str) -> Page:
        """Создаёт дополнительный браузерный контекст со своим хранилищем cookie."""
        context = self.browser.new_context(viewport={"width": 1440, "height": 960})
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(4500)
        page.on("pageerror", lambda _: self.errors.append("javascript"))
        page.on("console", self.check_console)
        page.goto(self.origin + "/account")
        self.sign_in(page, nick, password)
        return page

    def download(self, page: Page, number: str) -> bytes:
        """Получает настоящий файл из текущей карточки."""
        with page.expect_download(timeout=5000) as event:
            self.act(page, "download:" + number, ".bill-summary")
        self.assertEqual(event.value.suggested_filename, f"invoice-{number}.pdf")
        return event.value.path().read_bytes()

    def select(self, *keys: int) -> None:
        """Выбирает варианты кнопками товаров в списке."""
        for key in keys:
            self.act(self.page, f"add:product-{key}", "#goods")

    def confirm(self) -> str:
        """Сравнивает номер сервера с карточкой, открывшейся после подтверждения."""
        with self.page.expect_response(lambda r: r.url.endswith("/api/orders") and r.request.method == "POST") as event:
            self.act(self.page, "create")
        self.assertEqual(event.value.status, 201)
        number = event.value.json()["number"]
        expect(self.page.locator("h1")).to_contain_text(number)
        expect(self.page.locator(".bill-summary")).to_contain_text("Счёт не выставлен")
        expect(self.page.locator("[data-act^=download]")).to_have_count(0)
        return number


class GuestTests(LocalServer):
    """Проверяет общие экраны покупателя без регистрации и переход к личным данным."""

    def visit(self, root: bool = False) -> None:
        """Открывает учебную заявку в общем кабинете без приватных запросов."""
        page = self.page
        requests = []
        page.on("request", lambda req: requests.append(req.url))
        if root:
            page.goto(self.origin)
            self.act(page, "list", "nav")
            self.open_card(page, "853933")
        else:
            page.goto(self.origin + "/account#order/853933")
        expect(page.locator(".amount")).to_have_text("131 786 ₽")
        expect(page.locator("tbody tr")).to_have_count(10)
        expect(page.locator("nav .nav-link")).to_have_text(["Мои заявки", "Каталог", "Счета"])
        self.assertFalse(any("/api/orders" in url or "/api/manager" in url for url in requests))

    def test_canonical_link(self) -> None:
        """Обе входные страницы и обновление открывают каталог с доступным меню."""
        page = self.page
        for path in ("/", "/index.html", CATALOG_PATH):
            page.goto(self.origin + path)
            expect(page.locator("#goods .goods-title")).to_have_count(10)
            self.assertEqual(page.url, self.origin + CATALOG_PATH)
            page.reload()
            expect(page.locator("nav .nav-link")).to_have_text(["Мои заявки", "Каталог", "Счета"])
            expect(page.locator("#header .accent")).to_have_text("Новая заявка")
            expect(page.locator("nav [aria-current]")).to_have_text("Каталог")
        self.check_widths(page)
        self.act(page, "bills", "nav")
        expect(page.locator(".ref")).to_contain_text("DEMO-853933")
        with page.expect_download() as invoice:
            self.act(page, "download:853933")
        self.assertEqual(invoice.value.suggested_filename, "invoice-demo.pdf")
        self.act(page, "catalog", ".headright")
        expect(page.locator("#goods")).to_be_visible()
        self.act(page, "list", "nav")
        expect(page.locator(".registry-count")).to_have_text("Всего 1")
        self.act(page, "catalog", "nav")
        expect(page.locator("#goods")).to_be_visible()
        page.go_back()
        expect(page.locator("h1")).to_have_text("Мои заявки")
        page.go_forward()
        expect(page.locator("#goods")).to_be_visible()

    def test_guest_to_buyer(self) -> None:
        """Сохраняет выбранные товары при входе и отделяет личные документы от примера."""
        page = self.page
        page.goto(self.origin + CATALOG_PATH)
        self.select(2, 2)
        self.act(page, "review", "#basket")
        self.act(page, "signin", ".confirm-block")
        self.act(page, "register")
        email = "fromcart@example.com"
        self.credentials(page, email, self.password)
        page.fill("[name=confirmation]", self.password)
        page.click("#credentials button")
        expect(page.locator("#notice")).to_contain_text("Войдите")
        self.sign_in(page, email, self.password)
        expect(page.locator(".review-line input")).to_have_value("2")
        self.act(page, "list", "nav")
        expect(page.locator(".registry-count")).to_have_text("Всего 0")
        self.act(page, "bills", "nav")
        expect(page.locator(".registry-count")).to_have_text("Всего 0")
        self.assertNotIn("853933", page.text_content("body"))
        self.act(page, "review", ".headright")
        self.confirm()
        page.goto(self.origin)
        expect(page.locator("#goods")).to_be_visible()
        expect(page.locator("#header .accent")).to_have_text("Новая заявка")
        self.act(page, "list", "nav")
        expect(page.locator(".registry-count")).to_have_text("Всего 1")
        self.assertNotIn("853933", page.text_content("body"))
        self.exit_profile(page)

    def test_layout(self) -> None:
        """Проверяет обе точки входа, все изображения и возврат фокуса из диалога."""
        for root in (True, False):
            self.visit(root)
            page = self.page
            expect(page.locator("h1")).to_contain_text("853933")
            page.wait_for_function("document.images.length===10 && [...document.images].every(i=>i.naturalWidth)")
            self.check_widths(page)
            payer = page.locator('[data-act="payer"]')
            payer.press("Enter")
            expect(page.locator("dialog")).to_contain_text("buyer@example.com")
            self.check_widths(page)
            page.keyboard.press("Escape")
            expect(payer).to_be_focused()

    def test_stages(self) -> None:
        """Проверяет предыдущие этапы, нумерацию и неизменный итог при поиске."""
        self.visit()
        page = self.page
        for i, count, amount in ((0, 0, "Уточняется"), (1, 4, "54 734 ₽"), (2, 9, "131 786 ₽")):
            page.click(f'[data-act="step:{i}"]')
            expect(page.locator(".meter [aria-current]")).to_have_attribute("data-act", f"step:{i}")
            expect(page.locator(".bottom-total")).to_contain_text(f"Подобрано {count} из 10")
            expect(page.locator(".amount")).to_have_text(amount)
            expect(page.locator("tbody tr.pending")).to_have_count(10-count)
            if i < 2:
                expect(page.locator("[data-act^=download]")).to_have_count(0)
                expect(page.locator("body")).not_to_contain_text("DEMO-009")
                expect(page.locator(".bill-summary")).to_contain_text("Счёт не выставлен")
                page.click("[data-act=present]")
                expect(page.locator(".payment")).to_have_text("Не оплачен")
        expect(page.locator(".tab span")).to_have_text(["10", "9", "1"])
        page.click("[data-act=waiting]")
        expect(page.locator("tbody .num")).to_have_text("10")
        for part in ("DN160/110 45°", "4 шт.", "Вне счёта", "Уточняется"):
            expect(page.locator("tbody")).to_contain_text(part)
        page.click('[data-act="filter:matched"]')
        expect(page.locator("tbody tr")).to_have_count(9)
        page.fill("#rowSearch", "DEMO-008")
        expect(page.locator("tbody .num")).to_have_text("8")
        page.fill("#rowSearch", "нет такого")
        page.click("[data-act=resetRows]")
        expect(page.locator("tbody tr")).to_have_count(10)
        expect(page.locator(".amount")).to_have_text("131 786 ₽")

    def test_download(self) -> None:
        """Сравнивает имя, каждый байт и SHA-256 оригинала."""
        self.visit()
        with self.page.expect_download() as result:
            self.page.click(".bill-summary [data-act^=download]")
        self.assertEqual(result.value.suggested_filename, "invoice-demo.pdf")
        raw = result.value.path().read_bytes()
        self.assertEqual(raw, (storage.ROOT / "docs/materials/invoice-demo.pdf").read_bytes())
        self.assertEqual(hashlib.sha256(raw).hexdigest(),
                         "2ef1a0789df8505bd1e3615409a79b0af3f1978f07ba7931021730a383d8c7fd")

    def test_retry_document(self) -> None:
        """Отклоняет 404, HTML и подменённый документ. Повторная загрузка работает."""
        self.expected_failures = {404}
        self.visit()
        page = self.page
        downloads = []
        page.on("download", downloads.append)
        for status, mime, body in ((404, "text/plain", ""), (200, "text/html", "<html>"),
                                   (200, "application/pdf", "%PDF-fake%%EOF")):
            page.route("**/invoice-demo.pdf", lambda r: r.fulfill(status=status, content_type=mime, body=body), times=1)
            page.click(".actions [data-act^=download]")
            expect(page.locator("#toast")).to_contain_text("Не удалось скачать")
            expect(page.locator(".actions button")).to_be_enabled()
        self.assertFalse(downloads)
        with page.expect_download():
            page.click(".actions [data-act^=download]")

    def test_retry_json(self) -> None:
        """Проверяет отказ при недоступности данных и расхождении в одну копейку."""
        self.expected_failures = {503}
        data = json.loads((storage.ROOT / "docs/materials/order.json").read_bytes())
        data["totalKopecks"] += 1
        for code in (503, 200):
            self.page.route("**/order.json", lambda r: r.fulfill(status=code, json=data), times=1)
            self.page.goto(self.origin + "/account#order/853933")
            expect(self.page.locator(".problem")).to_contain_text("Не удалось")
            self.page.click(".problem button")
            expect(self.page.locator(".amount")).to_have_text("131 786 ₽")

    def test_product_text_and_kopecks(self) -> None:
        """Сохраняет общий итог при перераспределении копеек и выводит разметку текстом."""
        data = json.loads((storage.ROOT / "docs/materials/order.json").read_bytes())
        data["items"][0]["clientName"] = "<em>Труба</em>"
        for index, delta in ((0, 1), (6, -1)):
            item = data["items"][index]
            item["unitPriceKopecks"] += delta
            item["lineTotalKopecks"] += delta * item["quantity"]
        self.page.route("**/order.json", lambda r: r.fulfill(json=data))
        self.visit()
        expect(self.page.locator("tbody")).to_contain_text("<em>Труба</em>")
        expect(self.page.locator("tbody em")).to_have_count(0)
        expect(self.page.locator("tbody")).to_contain_text("2 038,01 ₽")


class LocalTests(LocalServer):
    """Проверяет формы, собственные документы и выбор среди нескольких заявок."""

    def test_local(self) -> None:
        """Проверяет регистрацию, неверный пароль, повторный вход и старый счёт."""
        self.expected_failures = {401}
        p = self.page
        self.new_buyer("client")
        self.check_widths(p)
        self.exit_profile(p)
        self.check_widths(p)
        self.credentials(p, "client@example.com", self.second)
        p.click("#credentials button")
        expect(p.locator("#notice")).to_contain_text("Неверный адрес или пароль")
        self.sign_in(p, storage.DEMO_EMAILS[0], self.password)
        self.open_card(p, "900001")
        self.check_widths(p)
        self.assertTrue(self.download(p, "900001").startswith(b"%PDF-"))
        self.exit_profile(p)
        self.assertNotIn("900001", p.content())
        self.assertNotIn(storage.DEMO_EMAILS[0], p.content())

    def test_independent_buyers(self) -> None:
        """Сверяет суммы и содержимое файлов двух владельцев в независимых контекстах."""
        self.new_buyer("empty")
        documents = []
        for index, password in enumerate((self.password, self.second)):
            p = self.separate(storage.DEMO_EMAILS[index], password)
            number = f"90000{index+1}"
            expect(p.locator(".registry-count")).to_have_text("Всего 1")
            self.open_card(p, number)
            expect(p.locator(".amount")).to_have_text(("131 786 ₽", "117 520 ₽")[index])
            raw = self.download(p, number)
            documents.append(raw)
            with pymupdf.open(stream=raw, filetype="pdf") as pdf:
                self.assertIn(number, pdf[0].get_text())
            self.act(p, "bills")
            expect(p.locator(".ref")).to_contain_text("DEMO-" + number)
        self.assertNotEqual(*documents)
        expect(self.page.locator(".registry-count")).to_have_text("Всего 0")
        self.act(self.page, "bills")
        expect(self.page.locator(".empty")).to_contain_text("Здесь появятся")

    def test_several_orders(self) -> None:
        """Проверяет сводки и доставляет задержанный ответ после смены заявки."""
        p = self.page
        p.goto(self.origin + "/account/")
        self.sign_in(p, "multi@example.com", self.multi)
        rows = p.locator(".registry-row:not(.reg-head)")
        expect(rows).to_have_count(2)
        for row in rows.all():
            for part in ("Часть подобрана", "Подобрано 9 из 10", "131 786 ₽"):
                expect(row).to_contain_text(part)
        self.check_widths(p)
        held = []
        p.route("**/orders/900003", lambda route: held.append((route, route.fetch())), times=1)
        self.act(p, "order:900003")
        expect(p.locator("main")).to_contain_text("Загружаем")
        self.act(p, "list", "nav")
        self.open_card(p, "900004")
        route, result = held.pop()
        self.assertEqual(result.status, 200)
        route.fulfill(response=result)
        self.download(p, "900004")
        expect(p.locator(".bill-label")).to_contain_text("900004")
        self.exit_profile(p)


class SessionTests(LocalServer):
    """Проверяет смену и завершение сеанса с общей cookie вкладок."""

    def test_shared_tabs(self) -> None:
        """Отбрасывает отложенный ответ после смены владельца в соседней вкладке."""
        p = self.page
        p.goto(self.origin + "/account")
        self.sign_in(p, storage.DEMO_EMAILS[0], self.password)
        tab = p.context.new_page()
        tab.goto(self.origin + "/account")
        self.open_card(tab, "900001")
        held = []
        p.route("**/orders/900001", lambda route: held.append((route, route.fetch())), times=1)
        self.act(p, "order:900001")
        expect(p.locator("main")).to_contain_text("Загружаем")
        self.exit_profile(tab)
        expect(p.locator("#credentials")).to_be_visible()
        self.sign_in(tab, storage.DEMO_EMAILS[1], self.second)
        expect(p.locator(".ref")).to_contain_text("900002")
        route, response = held.pop()
        route.fulfill(response=response)
        self.assertNotIn("900001", p.content())
        self.open_card(p, "900002")
        self.download(p, "900002")

    def test_silent_refresh(self) -> None:
        """Сохраняет незавершённую заявку при фоновом обновлении через двенадцать часов."""
        page = self.page
        page.clock.install()
        page.goto(self.origin + "/account")
        self.sign_in(page, storage.DEMO_EMAILS[0], self.password)
        self.act(page, "catalog")
        self.select(1)
        self.act(page, "manual")
        page.fill("[name=clientName]", "Труба для проверки")
        page.clock.fast_forward(1_800_000)
        expect(page.locator("#basket b")).to_have_text("1 позиция · 1 шт.")
        # Браузерные часы и срок хранения cookie в сетевом процессе независимы.
        page.context.clear_cookies(name=auth.COOKIE)
        with page.expect_response("**/api/auth/refresh") as renewed:
            page.clock.fast_forward(41_401_000)
        self.assertEqual(renewed.value.status, 200)
        expect(page.locator("[name=clientName]")).to_have_value("Труба для проверки")
        expect(page.locator("#basket b")).to_have_text("1 позиция · 1 шт.")
        self.assertEqual(page.evaluate("localStorage.length + sessionStorage.length"), 0)
        page.keyboard.press("Escape")
        self.act(page, "review", "#basket")
        expect(page.locator(".review-line")).to_have_count(1)
        self.exit_profile(page)

    def test_resume_without_access(self) -> None:
        """Возвращает профиль после сна и однократно повторяет отклонённое создание."""
        page = self.page
        page.goto(self.origin + "/account")
        self.sign_in(page, "multi@example.com", self.multi)
        other = page.context.new_page()
        other.goto(self.origin + "/account")
        expect(other.locator(".registry-count")).to_have_text("Всего 2")
        rotations = []
        page.context.on("response", lambda r: rotations.append(r.status) if r.url.endswith("/auth/refresh") else None)
        page.context.clear_cookies(name=auth.COOKIE)
        other.reload(wait_until="commit")
        page.reload()
        for tab in (page, other):
            expect(tab.locator(".registry-count")).to_have_text("Всего 2")
        self.assertEqual(rotations, [200])
        other.close()
        self.act(page, "catalog")
        self.select(1)
        self.act(page, "review", "#basket")
        self.expected_failures = {401}
        page.context.clear_cookies(name=auth.COOKIE)
        with page.expect_response("**/api/auth/refresh") as renewed:
            self.act(page, "create")
        self.assertEqual(renewed.value.status, 200)
        expect(page.locator(".bill-summary")).to_contain_text("Счёт не выставлен")
        self.act(page, "list")
        expect(page.locator(".registry-count")).to_have_text("Всего 3")
        self.exit_profile(page)

    def test_refresh_retry(self) -> None:
        """Оставляет карточку открытой при кратком отказе продления и повторяет попытку."""
        page = self.page
        self.expected_failures = {503}
        page.clock.install()
        page.goto(self.origin + "/account")
        self.sign_in(page, storage.DEMO_EMAILS[0], self.password)
        self.open_card(page, "900001")
        page.context.clear_cookies(name=auth.COOKIE)
        page.route("**/auth/refresh", lambda r: r.fulfill(status=503, json={}), times=1)
        with page.expect_response("**/api/auth/refresh") as outage:
            page.clock.fast_forward(43_201_000)
        self.assertEqual(outage.value.status, 503)
        expect(page.locator("h1")).to_contain_text("900001")
        with page.expect_response("**/api/auth/refresh") as restored:
            page.clock.fast_forward(31_000)
        self.assertEqual(restored.value.status, 200)
        expect(page.locator("h1")).to_contain_text("900001")
        self.exit_profile(page)

    def test_idle_expiration(self) -> None:
        """Убирает закрытые данные спустя семь суток даже без нажатий."""
        page = self.page
        page.clock.install()
        page.goto(self.origin + "/account")
        self.sign_in(page, storage.DEMO_EMAILS[0], self.password)
        self.open_card(page, "900001")
        page.clock.fast_forward(604_801_000)
        expect(page.locator("#notice")).to_contain_text("Сеанс истёк")
        expect(page.locator("[data-act^=download]")).to_be_hidden()
        self.assertNotIn("900001", page.text_content("body"))
        self.assertNotIn(storage.DEMO_EMAILS[0], page.text_content("body"))
        # Время на сервере настоящее, поэтому завершаем его сеанс отдельно.
        response = page.context.request.post(self.origin + "/api/auth/logout", data={},
                                             headers={"Origin": self.origin, "X-Buyer-Action": "1"})
        self.assertEqual(response.status, 200)
        self.assertFalse(self.errors)

    def test_retry_and_expiration(self) -> None:
        """Отличает временную ошибку от истечения сеанса на трёх маршрутах."""
        page = self.page
        page.goto(self.origin + "/account")
        self.expected_failures = {401, 503}
        page.route("**/api/orders", lambda r: r.fulfill(status=503, json={}), times=1)
        self.sign_in(page, storage.DEMO_EMAILS[0], self.password)
        expect(page.locator(".problem")).to_contain_text("временно недоступен")
        self.act(page, "retry")
        self.open_card(page, "900001")
        page.route("**/auth/logout", lambda r: r.fulfill(status=503, json={}), times=1)
        self.act(page, "profile")
        self.act(page, "logout")
        expect(page.locator(".problem")).to_contain_text("не подтверждено")
        self.assertNotIn("900001", page.content())
        self.act(page, "logout")
        expect(page.locator("#notice")).to_contain_text("Вы вышли")
        for path in ("orders/900001/invoice", "orders/900001", "orders"):
            self.sign_in(page, storage.DEMO_EMAILS[0], self.password)
            if path != "orders":
                self.open_card(page, "900001")
            else:
                expect(page.locator(".ref")).to_be_visible()
            page.route("**/api/" + path, lambda r: r.fulfill(status=401, json={}), times=1)
            if path.endswith("invoice"):
                self.act(page, "download:900001")
            else:
                page.reload()
            expect(page.locator("#notice")).to_contain_text("Сеанс истёк")
            self.assertNotIn("900001", page.content())
            self.assertNotIn(storage.DEMO_EMAILS[0], page.content())

class CatalogTests(LocalServer):
    """Связанные фильтры, клавиатура, состав и перенос отдельных строк."""

    def start_editor(self) -> None:
        """Открывает каталог покупателя без черновика."""
        page = self.page
        page.goto(self.origin + "/account")
        self.sign_in(page, storage.DEMO_EMAILS[0], self.password)
        self.act(page, "catalog", ".reg")
        expect(page.locator("#basket .primary")).to_be_disabled()

    def test_filters(self) -> None:
        """Проверяет доступные размеры, эквивалентный поиск и сохранение корзины."""
        self.start_editor()
        p = self.page
        variants = p.locator(".goods-title")
        expect(variants).to_have_count(10)
        for action in ("cat:Трубы", "dn:110", "extra:2 м"):
            self.act(p, action)
        expect(variants).to_contain_text("Ду110, 2 м")
        self.act(p, "dn:160")
        expect(variants).to_contain_text("DN160, 3 м")
        expect(p.locator("#filters")).not_to_contain_text("2 м")
        self.act(p, "cat:Отводы")
        for angle in ("45°", "87°"):
            self.act(p, "extra:" + angle)
            expect(variants).to_contain_text("DN110 " + angle)
        for title in ("Муфты", "Заглушки", "Клапаны"):
            self.act(p, "cat:" + title)
            expect(variants).to_have_count(1)
            expect(p.locator("#filters fieldset")).to_have_count(1)
        self.act(p, "cat:Тройники")
        self.act(p, "dn:160/110")
        expect(variants).to_contain_text("Цена уточняется")
        variants.press("Enter")
        expect(p.locator("#basket b")).to_have_text("1 позиция · 1 шт.")
        self.act(p, "clearFilters")
        for query, count in (("Ду110", 8), ("DN 110", 8), ("2 000 мм", 1), ("2 м", 1), ("100 мм", 0)):
            p.fill("#catalogSearch", query)
            expect(variants).to_have_count(count)
        self.act(p, "clearFilters")
        expect(variants).to_have_count(10)
        expect(p.locator("#basket")).to_contain_text("DN160/110")
        self.check_widths(p)

    def test_mixed_rows(self) -> None:
        """Вводит свободный текст, меняет единицы и повторяет одну строку."""
        self.start_editor()
        p = self.page
        self.select(1)
        self.act(p, "manual")
        name = "Труба <тест> & " + "Ж"*160
        p.fill("[name=clientName]", name)
        p.fill("[name=unit]", "м")
        p.fill("[name=quantity]", "0")
        p.click("#manual button")
        expect(p.locator("#manual p")).to_contain_text("целое")
        p.fill("[name=quantity]", "7")
        p.click("#manual button")
        expect(p.locator("#basket b")).to_have_text("2 позиции · 1 шт. · 7 м")
        self.act(p, "clearCart")
        p.keyboard.press("Escape")
        self.check_widths(p)
        self.act(p, "review", "#basket")
        self.check_widths(p)
        self.confirm()
        expect(p.locator("tbody")).to_contain_text(name)
        self.check_widths(p)
        self.act(p, "repeat")
        p.uncheck('[data-old="1"]')
        self.check_widths(p)
        self.act(p, "useOld")
        expect(p.locator(".review-line")).to_have_count(1)
        expect(p.locator(".review-line")).to_contain_text(name)
        p.fill(".review input", "1")
        self.confirm()
        expect(p.locator("tbody")).to_contain_text("1 м")

    def test_subset(self) -> None:
        """Скрывает категорию и размеры, которых уже нет на сервере."""
        p = self.page
        p.route("**/api/products", lambda route: route.fulfill(json=[
            product for product in route.fetch().json() if product["category"] != "Трубы"
        ]))
        self.start_editor()
        expect(p.locator(".goods-title")).to_have_count(7)
        expect(p.locator("#filters")).not_to_contain_text("Трубы")
        self.act(p, "cat:Отводы")
        expect(p.locator("#filters")).not_to_contain_text("Длина")

    def test_selection(self) -> None:
        """Сохраняет разные размеры и проверяет их после повторного входа."""
        self.start_editor()
        p = self.page
        self.select(1, 2, 2, 8)
        expect(p.locator("#basket b")).to_have_text("3 позиции · 4 шт.")
        self.act(p, "review", "#basket")
        number = self.confirm()
        self.exit_profile(p)
        self.sign_in(p, storage.DEMO_EMAILS[0], self.password)
        self.open_card(p, number)
        expect(p.locator("tbody tr")).to_have_count(3)
        self.act(p, "repeat")
        p.uncheck("#all")
        expect(p.locator("#applyOld")).to_be_disabled()
        p.check('[data-old="2"]')
        self.act(p, "useOld")
        expect(p.locator(".review-line")).to_contain_text("2 м")
        expect(p.locator(".review input")).to_have_value("2")
        self.act(p, "remove:product-2")
        expect(p.locator("#basket .primary")).to_be_disabled()

    def test_repeat_offer(self) -> None:
        """Переносит позиции по текущему прайсу без подтверждённого предложения."""
        p = self.page
        p.goto(self.origin + "/account")
        self.sign_in(p, storage.DEMO_EMAILS[0], self.password)
        self.open_card(p, "900001")
        self.act(p, "repeat")
        self.act(p, "useOld")
        expect(p.locator(".review-line")).to_have_count(10)
        self.assertNotEqual(self.confirm(), "900001")
        expect(p.locator(".pending")).to_have_count(10)
        expect(p.locator(".bill-label")).to_have_text("Предварительная стоимость")
        expect(p.locator(".amount")).to_have_text("131 786 ₽")
        for value in ("DEMO-", "после оплаты", "Не оплачен"):
            expect(p.locator("main")).not_to_contain_text(value)


class CreationTests(LocalServer):
    """Навигация, ошибки сохранения и защита от повторной отправки."""

    def test_new_order(self) -> None:
        """Ошибка сохраняет состав. Двойное нажатие не дублирует заявку."""
        self.new_buyer("repeat")
        p = self.page
        self.act(p, "catalog", ".reg")
        self.select(2, 2, 10)
        expect(p.locator("#basket b")).to_have_text("2 позиции · 3 шт.")
        self.act(p, "review", "#basket")
        p.click(".review .back")
        expect(p.locator("#basket b")).to_have_text("2 позиции · 3 шт.")
        self.act(p, "review", "#basket")
        for quantity in ("", "0", "-1", "1.5", "1000001"):
            p.fill('[data-qty="product-2"]', quantity)
            self.act(p, "create")
            expect(p.locator("[data-qty]:invalid")).to_have_count(1)
        p.fill('[data-qty="product-2"]', "2")
        self.expected_failures = {503}
        p.route("**/api/orders", lambda r: r.fulfill(status=503, json={}), times=1)
        self.act(p, "create")
        expect(p.locator("#toast")).to_contain_text("Сохранение не подтверждено")
        expect(p.locator(".review-line")).to_have_count(2)
        sent = []
        p.on("request", lambda r: sent.append(r.method) if r.url.endswith("/api/orders") else None)
        p.dblclick("[data-act=create]")
        expect(p.locator("tbody tr")).to_have_count(2)
        self.act(p, "list", ".overview")
        expect(p.locator(".registry-count")).to_have_text("Всего 1")
        self.assertEqual(sent.count("POST"), 1)
        self.act(p, "catalog", ".reg")
        self.select(4)
        self.act(p, "review", "#basket")
        self.confirm()
        self.exit_profile(p)
        self.sign_in(p, "repeat@example.com", self.password)
        expect(p.locator(".registry-count")).to_have_text("Всего 2")

    def test_order_list(self) -> None:
        """Проверяет счётчик, историю, прямые ссылки и возврат в каталог."""
        self.new_buyer("list")
        p = self.page
        numbers = []
        for index in range(1, 4):
            self.act(p, "catalog", ".reg")
            self.select(*range(1, index+1))
            self.act(p, "review", "#basket")
            numbers.append(self.confirm())
            self.act(p, "list", ".overview")
            expect(p.locator(".registry-count")).to_have_text(f"Всего {index}")
        p.reload()
        expect(p.locator(".ref")).to_have_text(["Заявка № "+n for n in reversed(numbers)])
        self.check_widths(p)
        for count, number in enumerate(numbers, 1):
            self.open_card(p, number)
            expect(p.locator("tbody tr")).to_have_count(count)
            p.go_back()
            expect(p.locator(".registry-count")).to_have_text("Всего 3")
            p.go_forward()
            expect(p.locator("h1")).to_contain_text(number)
            p.reload()
            expect(p.locator("h1")).to_contain_text(number)
            p.click("button.brand")
        self.assertNotIn("853933", p.text_content("body"))
        p.click("#header .accent")
        expect(p.locator("#goods")).to_be_visible()
        self.act(p, "list", "nav")
        expect(p.locator(".registry-count")).to_have_text("Всего 3")

    def test_draft_logout(self) -> None:
        """После смены пользователя не восстанавливает чужие товары или права."""
        self.new_buyer("draft")
        p = self.page
        self.act(p, "catalog", ".reg")
        self.select(2)
        tab = p.context.new_page()
        tab.goto(self.origin+"/account")
        self.exit_profile(tab)
        expect(p.locator("#credentials")).to_be_visible()
        self.sign_in(tab, storage.DEMO_EMAILS[1], self.second)
        expect(p.locator(".ref")).to_contain_text("900002")
        p.goto(self.origin + "/account#manager")
        expect(p.locator("h1")).to_have_text("Мои заявки")
        self.act(p, "catalog", ".reg")
        expect(p.locator(".basket-row")).to_have_count(0)
        self.assertEqual(p.evaluate("localStorage.length + sessionStorage.length"), 0)

class WorkflowTests(LocalServer):
    """Проходит полный путь покупателя и менеджера в отдельных контекстах."""

    def publish(self, page: Page, number: str) -> None:
        """Подтверждает именно тот документ, который сотрудник просмотрел."""
        self.act(page, "issue")
        expect(page.locator("dialog")).to_contain_text(number)
        self.act(page, "publish:" + number)
        expect(page.locator("#toast")).to_contain_text("Счёт выставлен")

    def test_handoff(self) -> None:
        """Выставляет частичный, обновлённый и полный счёт, проверяет независимость заявок."""
        self.new_buyer("owner")
        a = self.page
        b = self.separate(storage.DEMO_EMAILS[1], self.second)
        m = self.separate("manager@example.com", self.employee)
        self.act(a, "catalog", ".reg")
        for action in ("cat:Трубы", "dn:110", "extra:2 м"):
            self.act(a, action)
        self.select(2, 2)
        for action in ("cat:Тройники", "dn:160/110", "extra:45°"):
            self.act(a, action)
        self.select(10)
        self.act(a, "review", "#basket")
        first = self.confirm()
        self.act(a, "list", ".overview")
        self.act(a, "catalog", ".reg")
        self.select(2, 2, 1, 4)
        expect(a.locator("#basket b")).to_have_text("3 позиции · 4 шт.")
        self.act(a, "review", "#basket")
        second = self.confirm()
        self.act(a, "repeat")
        a.uncheck('[data-old="3"]')
        self.act(a, "useOld")
        self.act(a, "add:product-2", ".review")
        self.act(a, "remove:product-1", ".review")
        third = self.confirm()
        expect(a.locator("tbody")).to_contain_text("3 шт.")
        self.act(a, "list", ".overview")
        expect(a.locator(".registry-count")).to_have_text("Всего 3")
        self.open_card(a, first)
        self.act(m, "refresh")
        expect(m.locator(".ref").first).to_contain_text(third)
        self.check_widths(m)
        self.act(m, "begin:"+first)
        expect(m.locator("#issue")).to_be_disabled()
        self.act(a, "refresh")
        expect(a.locator(".meter .now")).to_have_text("Подбор товаров")
        self.act(m, "fill")
        expect(m.locator("#draftTotal")).to_contain_text("1 810 ₽")
        self.check_widths(m)
        m.once("dialog", lambda d: d.dismiss())
        self.act(m, "list", ".editing")
        expect(m.locator("#saveDraft")).to_be_enabled()
        self.act(m, "draft")
        expect(m.locator("#toast")).to_contain_text("Черновик сохранён")
        self.act(m, "list", ".editing")
        self.open_card(m, first)
        expect(m.locator("[data-field=price]")).to_have_value("905,00")
        self.act(m, "issue")
        m.click("dialog .secondary")
        a.reload()
        expect(a.locator(".amount")).to_have_text("1 810 ₽")
        expect(a.locator(".bill-label")).to_have_text("Предварительная стоимость")
        expect(a.locator("tbody .pending")).to_have_count(2)
        self.publish(m, first)
        self.act(a, "refresh")
        expect(a.locator(".amount")).to_have_text("1 810 ₽")
        expect(a.locator(".bottom-total")).to_contain_text("1 из 2")
        partial = self.download(a, first)
        with pymupdf.open(stream=partial, filetype="pdf") as pdf:
            text = " ".join(pdf[0].get_text().split())
            for part in (first, "owner@example.com", "Труба ПВХ", "1 810,00"):
                self.assertIn(part, text)
            self.assertNotIn("Тройник", text.split("Итого за")[0])
        self.act(m, "offer:2")
        m.fill("[data-field=name]", "Тройник <45°> & тест")
        m.fill("[data-field=eta]", "5 дней после оплаты")
        for value in ("0", "1,001", "-1", "1e2"):
            m.fill("[data-field=price]", value)
            expect(m.locator("#issue")).to_be_disabled()
        m.fill("[data-field=price]", "999,50")
        self.act(m, "draft")
        expect(m.locator("#saveDraft")).to_be_disabled()
        a.reload()
        self.assertEqual(self.download(a, first), partial)
        self.publish(m, first)
        self.act(a, "refresh")
        expect(a.locator(".amount")).to_have_text("2 809,50 ₽")
        expect(a.locator(".bottom-total")).to_contain_text("2 из 2")
        expect(a.locator(".payment")).to_have_text("Не оплачен")
        expect(a.locator("tbody")).to_contain_text("Тройник <45°> & тест")
        expect(a.locator(".meter .done")).to_have_count(3)
        with pymupdf.open(stream=self.download(a, first), filetype="pdf") as pdf:
            text = " ".join(pdf[0].get_text().split())
            self.assertIn("2 809,50", text)
            self.assertNotIn("после оплаты после оплаты", text)
        self.act(m, "list", ".editing")
        self.act(m, "begin:"+second)
        self.act(m, "offer:1")
        m.fill("[data-field=name]", "Собственное предложение")
        self.act(m, "fill")
        expect(m.locator("[data-field=name]").first).to_have_value("Собственное предложение")
        self.act(m, "omit:1")
        self.act(m, "fill")
        expect(m.locator("#draftTotal")).to_contain_text("4 303 ₽")
        self.publish(m, second)
        self.act(a, "list", ".overview")
        self.open_card(a, second)
        expect(a.locator(".amount")).to_have_text("4 303 ₽")
        expect(a.locator(".meter")).not_to_contain_text("Часть подобрана")
        self.act(a, "list", ".overview")
        self.open_card(a, third)
        expect(a.locator(".amount")).to_have_text("2 715 ₽")
        expect(a.locator(".bill-label")).to_have_text("Предварительная стоимость")
        self.act(a, "bills")
        expect(a.locator(".registry-count")).to_have_text("Всего 2")
        self.act(b, "refresh")
        expect(b.locator(".ref")).to_have_text("Заявка № 900002")
        a.goto(self.origin)
        expect(a.locator("#goods")).to_be_visible()
        self.assertEqual(a.url, self.origin + CATALOG_PATH)
        self.act(a, "bills", "nav")
        expect(a.locator(".registry-count")).to_have_text("Всего 2")

    def test_conflict(self) -> None:
        """При конфликте вкладок предлагает заново прочитать сохранённую версию."""
        self.expected_failures = {409}
        self.new_buyer("tabs")
        a = self.page
        self.act(a, "catalog", ".reg")
        self.select(1)
        self.act(a, "review", "#basket")
        number = self.confirm()
        m = self.separate("manager@example.com", self.employee)
        self.act(m, "begin:"+number)
        self.act(m, "fill")
        other = m.context.new_page()
        other.goto(m.url)
        self.act(other, "fill")
        other.fill("[data-field=price]", "78,90")
        self.act(other, "draft")
        expect(other.locator("#saveDraft")).to_be_disabled()
        self.act(m, "draft")
        expect(m.locator("dialog")).to_contain_text("Заявка изменилась")
        m.once("dialog", lambda dialog: dialog.accept())
        self.act(m, "refresh", "dialog")
        expect(m.locator("[data-field=price]")).to_have_value("78,90")


class PriceTests(LocalServer):
    """Предварительная стоимость, два вида PDF и независимые предложения менеджера."""

    def test_catalog_totals(self) -> None:
        """Проверяет весь прайс, ручное количество, удаление и расчёт при возврате к заявке."""
        self.new_buyer("price")
        p = self.page
        self.act(p, "catalog", ".reg")
        data = json.loads((storage.ROOT / "docs/materials/order.json").read_bytes())
        prices = []
        for item in data["items"]:
            amount = item["unitPriceKopecks"]
            if amount is None:
                prices.append("Цена уточняется")
            else:
                prices.append(f"{amount//100:,} ₽ / {item['unit']}".replace(",", " "))
        expect(p.locator("#goods .unit-price")).to_have_text(prices)
        self.check_widths(p)
        self.select(1, 2)
        p.fill('#basket [data-qty="product-2"]', "2")
        expect(p.locator("#basket [data-subtotal]")).to_have_text(["2 038 ₽", "1 810 ₽"])
        expect(p.locator("#basket b")).to_have_text("2 позиции · 3 шт.")
        expect(p.locator("#basket .estimate strong")).to_have_text("3 848 ₽")
        self.select(10)
        expect(p.locator("#basket .estimate strong")).to_have_text("3 848 ₽")
        expect(p.locator("#basket .estimate small")).to_contain_text("Стоимость одной позиции уточняется")
        self.act(p, "remove:product-2", "#basket")
        expect(p.locator("#basket .estimate strong")).to_have_text("2 038 ₽")
        self.act(p, "remove:product-1", "#basket")
        expect(p.locator("#basket .estimate strong")).to_have_text("Стоимость уточняется")
        self.select(1, 2, 2)
        self.check_widths(p)
        p.set_viewport_size({"width": 360, "height": 800})
        expect(p.locator("#mobileBasket")).to_contain_text("3 848 ₽")
        self.act(p, "review", "#mobileBasket")
        expect(p.locator(".review [data-subtotal]")).to_have_text(["Вне расчёта", "2 038 ₽", "1 810 ₽"])
        self.act(p, "dec:product-2", ".review")
        expect(p.locator(".review .estimate strong")).to_have_text("2 943 ₽")
        self.act(p, "add:product-2", ".review")
        expect(p.locator(".review .estimate strong")).to_have_text("3 848 ₽")
        self.check_widths(p)
        number = self.confirm()
        expect(p.locator(".amount")).to_have_text("3 848 ₽")
        expect(p.locator(".positions caption")).to_contain_text("предварительные")
        self.check_widths(p)
        self.exit_profile(p)
        self.sign_in(p, "price@example.com", self.password)
        expect(p.locator(".reg-total")).to_contain_text("3 848 ₽")
        expect(p.locator(".reg-total")).to_contain_text("Предварительная стоимость")
        self.check_widths(p)
        self.open_card(p, number)
        with p.expect_download() as result:
            self.act(p, "requestPdf:" + number, ".bill-summary")
        self.assertEqual(result.value.suggested_filename, f"order-{number}.pdf")
        with pymupdf.open(stream=result.value.path().read_bytes(), filetype="pdf") as pdf:
            text = " ".join(pdf[0].get_text().split())
            for value in (number, "price@example.com", "2 038,00", "1 810,00", "3 848,00 ₽",
                          "Тройник", "Вне расчёта", "не является счётом"):
                self.assertIn(value, text)

    def test_unknown_then_confirmed(self) -> None:
        """Цена тройника из личного счёта не переносится в документы и каталог новой заявки."""
        self.new_buyer("unknown")
        p = self.page
        self.act(p, "catalog", ".reg")
        self.select(10)
        self.act(p, "review", "#basket")
        expect(p.locator(".estimate")).to_have_text("Стоимость уточняется")
        number = self.confirm()
        expect(p.locator(".amount")).to_have_text("Стоимость уточняется")
        self.check_widths(p)
        m = self.separate("manager@example.com", self.employee)
        self.act(m, "begin:" + number)
        self.act(m, "offer:1")
        m.fill("[data-field=name]", "Тройник ПВХ")
        m.fill("[data-field=price]", "999,50")
        self.act(m, "issue")
        self.act(m, "publish:" + number)
        expect(m.locator("#toast")).to_contain_text("Счёт выставлен")
        p.reload()
        expect(p.locator(".amount")).to_have_text("999,50 ₽")
        self.check_widths(p)
        invoice = self.download(p, number)
        with p.expect_download() as result:
            self.act(p, "requestPdf:" + number, ".bill-summary")
        request = result.value.path().read_bytes()
        self.assertNotEqual(invoice, request)
        with pymupdf.open(stream=request, filetype="pdf") as pdf:
            self.assertNotIn("999,50", pdf[0].get_text())
            self.assertIn("Всё подобрано", pdf[0].get_text())
        self.act(p, "list", ".overview")
        expect(p.locator(".reg-total")).to_contain_text("Не оплачен")
        self.open_card(p, number)
        self.act(p, "repeat")
        self.act(p, "useOld")
        expect(p.locator(".estimate")).to_have_text("Стоимость уточняется")
        self.assertNotEqual(number, self.confirm())
        expect(p.locator(".amount")).to_have_text("Стоимость уточняется")


