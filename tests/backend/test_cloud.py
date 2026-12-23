"""Изоляция облачного запуска, проверка адресов и сборки публичной ссылки."""

import os
import secrets
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import Request

from backend import auth, storage
from backend.main import create_app
from tools.build_site import ACCOUNT_URL, CATALOG_PATH, redirect_html


class CloudTests(unittest.IsolatedAsyncioTestCase):
    """Проверяет настройки Railway без сети и доступа к рабочим профилям."""

    def setUp(self) -> None:
        """Использует вымышленные имя сервиса и ключи на время одного теста."""
        self.origin = "https://example.up.railway.app"
        self.config = auth.Settings(
            secrets.token_urlsafe(48), origin=self.origin, database=Path("/data/buyers.sqlite3"),
            cloud_port=8234, redis_port=16853,
            redis_url=f"redis://default:{secrets.token_hex(36)}@redis.railway.internal:6379",
        )

    def test_mode(self) -> None:
        """Внешний HTTPS не получает порт процесса, секреты не попадают в описание объекта."""
        config = self.config
        env = dict(BUYER_MODE="cloud", BUYER_ORIGIN=self.origin, PORT="8234",
                   BUYER_SECRET=config.secret, BUYER_REDIS_URL=config.redis_url)
        with patch.dict(os.environ, env, clear=True), patch.object(auth, "database_path", return_value=config.database):
            self.assertEqual(auth.Settings.environment(False), config)
            with self.assertRaises(ValueError):
                auth.Settings.environment(True)
            os.environ["BUYER_ORIGIN"] = self.origin + CATALOG_PATH
            self.assertEqual(auth.Settings.environment(False), config)
            for suffix in ("/account", "/account#list", "?redirect=123", ".evil.example" + CATALOG_PATH):
                os.environ["BUYER_ORIGIN"] = self.origin + suffix
                with self.assertRaises(ValueError):
                    auth.Settings.environment(False)
        self.assertTrue(config.secure)
        self.assertNotIn(config.secret, repr(config))
        self.assertNotIn(config.redis_url, repr(config))
        for change in (dict(secret="short"), dict(cloud_port=0), dict(redis_url=None),
                       dict(redis_url="redis://localhost:6379"), dict(origin=self.origin + "/"),
                       dict(origin=self.origin + ":8234"), dict(origin="http://example.up.railway.app")):
            with self.assertRaises(ValueError):
                replace(config, **change)

    def test_volume_required(self) -> None:
        """Даже при наличии переменной без фактического монтирования база не создаётся."""
        with patch.dict(os.environ, {"BUYER_MODE": "cloud"}, clear=True):
            with self.assertRaises(RuntimeError):
                storage.database_path()
            os.environ["RAILWAY_VOLUME_MOUNT_PATH"] = "/data"
            with patch.object(Path, "read_text", return_value="1 2 3 4 / rw"):
                with self.assertRaises(RuntimeError):
                    storage.database_path()
            with patch.object(Path, "read_text", return_value="1 2 3 4 /data rw"):
                self.assertEqual(storage.database_path(), self.config.database)

    async def test_hosts(self) -> None:
        """Разрешает служебному имени только живость и не принимает его как Origin."""
        app = create_app(self.config)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=self.origin) as client:
            check = {"Host": "healthcheck.railway.app"}
            self.assertEqual((await client.get("/account")).status_code, 200)
            self.assertEqual((await client.get("/health/live", headers=check)).status_code, 200)
            self.assertEqual((await client.get("/account", headers=check)).status_code, 400)
            self.assertEqual((await client.get("/", headers={"Host": "example.org"})).status_code, 400)
            headers = {"Origin": "https://healthcheck.railway.app", "X-Buyer-Action": "1"}
            self.assertEqual((await client.post("/api/auth/login", headers=headers, json={})).status_code, 403)

    async def test_auth_origin(self) -> None:
        """Вход и регистрация требуют свой источник и защитный заголовок даже для гостя."""
        app = create_app(self.config)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=self.origin) as client:
            for action in ("register", "login"):
                for headers in (
                    {"X-Buyer-Action": "1"},
                    {"X-Buyer-Action": "1", "Origin": "null"},
                    {"X-Buyer-Action": "1", "Origin": "https://example.org"},
                    {"Origin": self.origin},
                ):
                    with self.subTest(action=action, headers=headers):
                        result = await client.post("/api/auth/" + action, headers=headers, json={})
                        self.assertEqual(result.status_code, 403)

    def test_proxy(self) -> None:
        """Лимит учитывает только нормализованный адрес от внутреннего HTTPS-прокси."""
        app = create_app(self.config)
        headers = [(b"x-real-ip", b"192.0.2.1"), (b"x-forwarded-proto", b"https"),
                   (b"x-forwarded-for", b"192.0.2.3")]
        scope = dict(type="http", app=app, client=("100.64.1.7", 5000), headers=headers)
        self.assertEqual(auth.client_address(Request(scope)), "192.0.2.1")
        scope["client"] = ("8.8.8.8", 5000)
        self.assertEqual(auth.client_address(Request(scope)), "8.8.8.8")
        scope["client"] = ("10.0.0.1", 5000)
        scope["headers"] = [*headers, (b"x-real-ip", b"192.0.2.4")]
        self.assertEqual(auth.client_address(Request(scope)), "10.0.0.1")
        app.state.settings = auth.Settings(secrets.token_hex(32), allow_local_http=True)
        self.assertEqual(auth.client_address(Request({**scope, "headers": headers[:2]})), "10.0.0.1")

    def test_static_link(self) -> None:
        """Старые закладки переводят сразу в каталог, без второй реализации."""
        html = redirect_html()
        self.assertEqual(CATALOG_PATH, "/account#catalog")
        self.assertEqual(ACCOUNT_URL, "https://web-production-5a987f24.up.railway.app/account#catalog")
        self.assertIn(f'content="0; url={ACCOUNT_URL}"', html)
        self.assertIn(f'href="{ACCOUNT_URL}"', html)
        self.assertNotIn("<script", html)
        self.assertNotIn("853933", html)
