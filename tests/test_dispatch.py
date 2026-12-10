import importlib.util
from pathlib import Path
import sqlite3
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


def load_plugin():
    api = ModuleType("astrbot.api")
    api.AstrBotConfig = dict
    api.logger = Mock()
    star = ModuleType("astrbot.api.star")
    star.Context = object

    class Star:
        def __init__(self, context):
            self.context = context

    star.Star = Star
    paths = ModuleType("astrbot.core.utils.astrbot_path")
    paths.get_astrbot_plugin_data_path = Mock()
    modules = {module.__name__: module for module in (api, star, paths)}
    with patch.dict(sys.modules, modules):
        path = Path(__file__).resolve().parents[1] / "main.py"
        spec = importlib.util.spec_from_file_location("cloud_relay_plugin", path)
        plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin)
    return plugin


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.module = load_plugin()
        self.handler = AsyncMock(return_value=True)
        star = SimpleNamespace(
            activated=True, star_cls=SimpleNamespace(receive_cloud_event=self.handler)
        )
        self.context = SimpleNamespace(get_registered_star=Mock(return_value=star))
        self.relay = self.module.CloudRelay(self.context)
        self.relay.url = "https://relay.example.com/cloud-relay"
        self.relay.ignored = {"same-device"}
        self.relay.routes = self.module.parse_routes(
            ["codex.report astrbot_plugin_codex_bridge test:FriendMessage:admin"]
        )
        self.relay.db = sqlite3.connect(":memory:")
        self.addAsyncCleanup(self.relay.terminate)
        self.relay.db.execute("""
            CREATE TABLE receipts (relay, source, event_id, received,
                                   PRIMARY KEY (relay, source, event_id))
        """)
        self.event = {
            "source": "laptop",
            "event_id": "report:1",
            "topic": "codex.report",
        }

    async def test_retry_acknowledges_previously_received_event_after_route_removal(
        self,
    ):
        self.assertTrue(await self.relay.deliver(self.event))
        self.relay.routes = {}
        self.assertTrue(await self.relay.deliver(self.event))
        self.handler.assert_awaited_once_with(self.event, "test:FriendMessage:admin")

    async def test_unrouted_event_is_retained_and_mirror_is_acked(self):
        self.assertFalse(
            await self.relay.deliver({**self.event, "topic": "harness.report"})
        )
        self.assertTrue(
            await self.relay.deliver({**self.event, "source": "same-device"})
        )
        self.handler.assert_not_awaited()

    def test_device_routes_are_explicit_and_publish_to_exact_inbox(self):
        plugin = self.module.CloudRelay(
            self.context,
            {
                "url": "https://relay.example.com/cloud-relay",
                "devices": ["laptop laptop-inbox Main laptop"],
            },
        )
        self.assertEqual(plugin.device_destination("laptop"), "laptop-inbox")
        with self.assertRaisesRegex(ValueError, "未配置"):
            plugin.device_destination("unknown")
