"""Проверка отказа на собственном одноразовом контейнере Redis."""

import asyncio
import io
import os
import secrets
import socket
import subprocess
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx

from backend import auth, storage
from backend.main import create_app


async def docker(*args: str) -> str:
    """Выполняет заданную команду Docker с ограничением времени."""
    result = await asyncio.to_thread(
        subprocess.run, ["docker", *args], check=True, capture_output=True, text=True, timeout=45
    )
    return result.stdout.strip()


@unittest.skipUnless(os.getenv("BUYER_ALLOW_TEST_CONTAINER") == "1", "Нужно разрешение на отдельный контейнер")
class RedisOutageTests(unittest.IsolatedAsyncioTestCase):
    """Отдельный Redis позволяет проверить реальные обрывы без доступа к чужим ключам."""

    async def wait_ready(self, client: httpx.AsyncClient) -> None:
        """Дожидается успешной проверки обеих зависимостей после запуска."""
        for attempt in range(30):
            result = await client.get("/health/ready")
            if result.status_code == 200:
                self.assertEqual(result.json(), {"sqlite": True, "redis": True})
                return
            await asyncio.sleep(0.3)
        self.fail("Истекло время ожидания Redis")

    async def test_stop_and_restore(self) -> None:
        """Проверяет вход, подтверждение, выход и восстановление при перезапуске Redis."""
        storage.LOCAL.mkdir(exist_ok=True)
        self.enterContext(redirect_stdout(io.StringIO()))
        temp = self.enterContext(TemporaryDirectory(dir=storage.LOCAL))
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        container = await docker(
            "create", "--name", "buyer-cabinet-test-" + uuid4().hex,
            "-p", f"127.0.0.1:{port}:6379", "--tmpfs", "/data", "redis:7.4-alpine",
            "redis-server", "--save", "", "--appendonly", "no",
        )
        self.addAsyncCleanup(docker, "rm", "-f", container)
        await docker("start", container)
        settings = auth.Settings(
            secrets.token_hex(32), allow_local_http=True, database=Path(temp) / "test.db",
            redis_port=port, namespace="buyer:test:" + uuid4().hex + ":",
        )
        app = create_app(settings)
        await self.enterAsyncContext(app.router.lifespan_context(app))
        client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=settings.origin,
            headers={"origin": settings.origin, "x-buyer-action": "1"},
        ))
        await self.wait_ready(client)
        data = {"email": "outage@example.com", "password": secrets.token_hex(20)}
        await client.post("/api/auth/register", json={**data, "confirmation": data["password"]})
        self.assertEqual((await client.post("/api/auth/login", json=data)).status_code, 200)
        account = await storage.lookup(settings.database, data["email"])
        manager = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=settings.origin,
            headers={"origin": settings.origin, "x-buyer-action": "1"},
        ))
        employee = {"email": "worker@example.com", "password": secrets.token_hex(20)}
        await storage.create_manager(settings.database, employee["email"], auth.PASSWORDS.hash(employee["password"]))
        await manager.post("/api/auth/login", json=employee)
        order = await client.post("/api/orders", json={"items": [{"productId": "product-1", "quantity": 1}]})
        work = "/api/manager/orders/" + order.json()["number"]
        await manager.post(work + "/start", json={})
        draft = {"expectedVersion": 2, "offers": [{"lineId": 1, "supplierName": "Труба", "unitPriceKopecks": 1}]}
        self.assertEqual((await manager.put(work + "/draft", json=draft)).status_code, 200)
        before = await storage.summaries(settings.database, account.id, app.state.products)
        await docker("stop", container)
        health = await client.get("/health/ready")
        self.assertEqual(health.status_code, 503)
        self.assertEqual(health.json(), {"sqlite": True, "redis": False})
        self.assertEqual((await client.get("/health/live")).status_code, 200)
        self.assertEqual((await client.get("/")).status_code, 307)
        self.assertEqual((await client.get("/account")).status_code, 200)
        self.assertEqual((await client.get("/api/catalog")).status_code, 200)
        self.assertEqual((await client.get("/materials/order.json")).status_code, 200)
        self.assertEqual((await client.get("/api/me")).status_code, 503)
        self.assertEqual((await client.get("/api/orders/" + order.json()["number"] + "/pdf")).status_code, 503)
        self.assertEqual((await client.post("/api/auth/login", json=data)).status_code, 503)
        self.assertEqual((await client.post("/api/auth/refresh", json={})).status_code, 503)
        self.assertEqual((await client.post("/api/auth/logout", json={})).status_code, 503)
        body = {"items": [{"clientName": "Труба", "quantity": 1, "unit": "шт."}]}
        self.assertEqual((await client.post("/api/orders", json=body)).status_code, 503)
        self.assertEqual((await manager.put(work + "/draft", json={"expectedVersion": 3, "offers": []})).status_code, 503)
        self.assertEqual((await manager.post(work + "/invoice", json={"expectedVersion": 3})).status_code, 503)
        self.assertEqual(await storage.summaries(settings.database, account.id, app.state.products), before)
        await docker("start", container)
        await self.wait_ready(client)
        await manager.post("/api/auth/login", json=employee)
        self.assertEqual((await manager.get(work)).json()["version"], 3)
        self.assertEqual((await client.get("/api/me")).status_code, 401)
        self.assertEqual((await client.post("/api/auth/login", json=data)).status_code, 200)
        self.assertEqual((await client.post("/api/orders", json=body)).status_code, 201)
        self.assertEqual((await client.post("/api/auth/logout", json={})).status_code, 200)
