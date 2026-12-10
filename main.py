"""AstrBot adapter for the generic cloud relay protocol."""

import asyncio
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout
from astrbot.api import AstrBotConfig, logger
from astrbot.api.star import Context, Star
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path


NAME = "astrbot_plugin_cloud_relay"
IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
RECEIPT_LIFETIME = 8 * 24 * 60 * 60


def relay_url(url):
    parts = urlsplit(url)
    if (
        not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or (
            parts.scheme != "https"
            and not (
                parts.scheme == "http"
                and parts.hostname in {"127.0.0.1", "::1", "localhost"}
            )
        )
    ):
        raise ValueError("云中继需要 HTTPS，本机测试可使用环回 HTTP。")
    return url.rstrip("/")


def parse_routes(items):
    routes = {}
    for item in items:
        fields = item.split(maxsplit=2) if isinstance(item, str) else []
        if len(fields) < 2:
            raise ValueError("路由需要主题和目标插件。")
        topic, plugin, *session = fields
        if (
            topic in routes
            or not IDENTIFIER.fullmatch(topic)
            or not re.fullmatch(r"astrbot_plugin_[a-z0-9_]+", plugin)
        ):
            raise ValueError("路由格式为“主题 插件名 [会话]”，每个主题仅配置一次。")
        routes[topic] = (plugin, session[0] if session else "")
    return routes


class CloudRelay(Star):
    def __init__(self, context: Context, config: AstrBotConfig = None):
        super().__init__(context)
        self.config = config or {}
        self.http = None
        self.db = None
        self.worker = None
        self.device_routes = {}

    async def initialize(self):
        url = str(self.config.get("url", "")).strip()
        if not url:
            return
        self.url = relay_url(url)
        self.consumer_key = str(self.config.get("consumer_key", "")).strip()
        self.publisher_key = str(self.config.get("publisher_key", "")).strip()
        self.routes = parse_routes(self.config.get("routes", []))
        if self.routes.get("codex.report", ("",))[0] == "astrbot_plugin_codex_bridge":
            self.routes.setdefault("codex.task.update", self.routes["codex.report"])
        self.device_routes = self.parse_devices(self.config.get("devices", []))
        self.ignored = frozenset(self.config.get("ignore_sources", []))
        self.interval = max(1, min(300, int(self.config.get("poll_seconds", 3))))
        if self.consumer_key:
            data_dir = Path(get_astrbot_plugin_data_path()) / NAME
            data_dir.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(data_dir / "receipts.sqlite")
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS receipts (
                    relay TEXT, source TEXT, event_id TEXT, received INTEGER,
                    PRIMARY KEY (relay, source, event_id)
                )
            """)
        self.http = ClientSession(timeout=ClientTimeout(total=20))
        if self.consumer_key:
            self.worker = asyncio.create_task(self.run(), name="astrbot-cloud-relay")

    @staticmethod
    def parse_devices(items):
        result = {}
        inboxes = set()
        for item in items:
            fields = item.split(maxsplit=2) if isinstance(item, str) else []
            if (
                len(fields) < 2
                or not IDENTIFIER.fullmatch(fields[0])
                or not IDENTIFIER.fullmatch(fields[1])
                or fields[0] == "local"
            ):
                raise ValueError("设备格式为「设备名 云端收件箱 [显示名]」。")
            if fields[0] in result or fields[1] in inboxes:
                raise ValueError("设备发布凭据名和设备收件箱都必须唯一。")
            inboxes.add(fields[1])
            result[fields[0]] = {
                "inbox": fields[1],
                "label": fields[2] if len(fields) == 3 else fields[0],
            }
        return result

    def device_destination(self, device):
        routes = self.device_routes or self.parse_devices(
            self.config.get("devices", [])
        )
        if device not in routes:
            raise ValueError(f"未配置云端 Codex 设备：{device}")
        return routes[device]["inbox"]

    async def terminate(self):
        if self.worker:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
            self.worker = None
        if self.http:
            await self.http.close()
            self.http = None
        if self.db:
            self.db.close()
            self.db = None

    async def request(self, method, path, key, **options):
        async with self.http.request(
            method,
            self.url + path,
            headers={"Authorization": "Bearer " + key},
            allow_redirects=False,
            **options,
        ) as response:
            if response.status not in (200, 202):
                raise ClientError(f"HTTP {response.status}")
            return await response.json()

    async def publish_cloud_event(self, topic, event_id, payload, destination=""):
        """Publish structured JSON using this installation's publisher credential."""
        if not self.http or not self.publisher_key:
            raise RuntimeError("未启用云端发布凭据。")
        packet = {"topic": topic, "event_id": event_id, "payload": payload}
        if destination:
            if not isinstance(destination, str) or not IDENTIFIER.fullmatch(
                destination
            ):
                raise ValueError("无效的目标收件箱。")
            packet["destination"] = destination
        return await self.request(
            "POST",
            "/v1/events",
            self.publisher_key,
            json=packet,
        )

    async def deliver(self, event):
        if event["source"] in self.ignored:
            return True
        key = (self.url, event["source"], event["event_id"])
        if self.db.execute(
            "SELECT 1 FROM receipts WHERE relay=? AND source=? AND event_id=?", key
        ).fetchone():
            return True
        route = self.routes.get(event["topic"])
        if route is None:
            return False
        plugin, session = route
        star = self.context.get_registered_star(plugin)
        if not star or not star.activated:
            return False
        handler = getattr(star.star_cls, "receive_cloud_event", None)
        if not callable(handler) or not await handler(event, session):
            return False
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO receipts VALUES (?, ?, ?, ?)",
                (*key, int(time.time())),
            )
        return True

    async def poll_page(self, after):
        response = await self.request(
            "GET", "/v1/inbox", self.consumer_key, params={"after": after}
        )
        events = response["events"]
        ack = []
        for event in events:
            try:
                if await self.deliver(event):
                    ack.append(event["seq"])
            except Exception as exc:
                logger.warning(
                    "云中继事件 %s 未交付（%s）。", event["seq"], type(exc).__name__
                )
        if ack:
            await self.request(
                "POST", "/v1/ack", self.consumer_key, json={"sequences": ack}
            )
        return events[-1]["seq"] if events else 0

    async def run(self):
        delay = self.interval
        while True:
            try:
                with self.db:
                    self.db.execute(
                        "DELETE FROM receipts WHERE received <= ?",
                        (int(time.time()) - RECEIPT_LIFETIME,),
                    )
                after = await self.poll_page(0)
                while after:
                    after = await self.poll_page(after)
                delay = self.interval
            except Exception as exc:
                logger.warning(
                    "云中继收件失败（%s）。",
                    str(exc) if type(exc) is ClientError else type(exc).__name__,
                )
                delay = min(300, max(5, delay * 2))
            await asyncio.sleep(delay)
