import asyncio
import json
import logging
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

PLUGIN_DIR = Path(__file__).parents[1]
sys.path.insert(0, str(PLUGIN_DIR.parent))


def install_astrbot_stubs():
    root = types.ModuleType("astrbot")
    root.__path__ = []
    api = types.ModuleType("astrbot.api")
    api.__path__ = []
    api.logger = logging.getLogger("astrbot-test")
    event_module = types.ModuleType("astrbot.api.event")
    star_module = types.ModuleType("astrbot.api.star")
    web_module = types.ModuleType("astrbot.api.web")

    class Filter:
        EventMessageType = SimpleNamespace(PRIVATE_MESSAGE=1, GROUP_MESSAGE=2)

        @staticmethod
        def _decorator(*_args, **_kwargs):
            return lambda fn: fn

        event_message_type = _decorator
        on_decorating_result = _decorator
        after_message_sent = _decorator
        on_llm_request = _decorator

    class Star:
        def __init__(self, *_args, **_kwargs):
            pass

    class StarTools:
        @staticmethod
        def get_data_dir(_name):
            return tempfile.gettempdir()

    event_module.AstrMessageEvent = type("AstrMessageEvent", (), {})
    event_module.filter = Filter
    star_module.Context = type("Context", (), {})
    star_module.Star = Star
    star_module.StarTools = StarTools
    star_module.register = lambda *_args, **_kwargs: lambda cls: cls
    web_module.request = SimpleNamespace(query={})
    sys.modules.update(
        {
            "astrbot": root,
            "astrbot.api": api,
            "astrbot.api.event": event_module,
            "astrbot.api.star": star_module,
            "astrbot.api.web": web_module,
        }
    )


if "astrbot.api.event" not in sys.modules:
    install_astrbot_stubs()

from astrbot_plugin_perspective_memory.main import (
    PerspectiveMemoryPlugin,
    _audience,
    _persona,
)
from astrbot_plugin_perspective_memory.store import MemoryStore
from astrbot_plugin_perspective_memory.reflection import same_user_allowed


class DummyEvent:
    persona_id = "stale-default"

    def __init__(self, values):
        self.values = values

    def get_extra(self, key):
        return self.values.get(key)


class FakeNightContext:
    def __init__(self, reply_factory):
        self.reply_factory = reply_factory
        self.prompt = ""
        self.system_prompt = ""
        self.calls = 0

    async def get_current_chat_provider_id(self, _session_id):
        return "offline-fake-model"

    async def llm_generate(self, *, chat_provider_id, system_prompt, prompt):
        self.calls += 1
        self.prompt = prompt
        self.system_prompt = system_prompt
        return SimpleNamespace(completion_text=self.reply_factory(prompt))


class FakeRetrievalStore:
    def __init__(self, opinion, evidence):
        self.opinion = opinion
        self.evidence_row = evidence

    def session_identity(self, _session_id):
        return {"platform": "p", "bot_id": "bot", "user_id": "bob"}

    def audience_identity(self, _audience, _user):
        return {}

    def opinions(self, _persona):
        return [self.opinion]

    def evidence(self, _ids, **_kwargs):
        return [self.evidence_row]

    def labels(self, _ids):
        return {self.evidence_row["id"]: self.evidence_row.get("speaker_name", "对话方")}

    def scoped_candidates(self, *args, **kwargs):
        return []

    def related(self, *args):
        return []

    def excluded_evidence(self, *args):
        return set()

    def recent(self, *_args, **kwargs):
        return []


class PerspectiveLogicOfflineTests(unittest.TestCase):
    def test_resolved_persona_overrides_stale_event_attribute(self):
        self.assertEqual(
            _persona(DummyEvent({"persona_id": "resolved"}))[0], "resolved"
        )

    def test_missing_group_id_uses_a_session_scoped_fallback(self):
        first = _audience("group", "p", "bot", "alice", "", "p:group:g1")
        second = _audience("group", "p", "bot", "alice", "", "p:group:g2")
        self.assertNotEqual(first, second)

    def test_same_user_sharing_allows_public_group_and_own_dm_only(self):
        group = (
            "girl",
            "p",
            "bot",
            "group:p:bot:g1",
            "alice",
            "p:group:g1",
            "c1",
        )
        private = (
            "girl",
            "p",
            "bot",
            "dm:p:bot:alice",
            "alice",
            "p:private:alice",
            "c2",
        )

        def source(audience, user, *, persona="girl", platform="p", bot="bot"):
            return {
                "persona_id": persona,
                "platform": platform,
                "bot_id": bot,
                "audience_key": audience,
                "user_id": user,
                "session_id": "different-session",
                "cid": "different-cid",
            }

        self.assertTrue(same_user_allowed(source("group:p:bot:g1", "bob"), group))
        self.assertTrue(same_user_allowed(source("dm:p:bot:alice", "alice"), group))
        self.assertFalse(same_user_allowed(source("dm:p:bot:bob", "bob"), group))
        self.assertFalse(same_user_allowed(source("group:p:bot:g2", "alice"), group))
        self.assertTrue(same_user_allowed(source("group:p:bot:g2", "alice"), private))
        self.assertTrue(same_user_allowed(source("dm:p:bot:alice", "alice"), private))
        self.assertFalse(same_user_allowed(source("group:p:bot:g1", "bob"), private))
        self.assertFalse(
            same_user_allowed(source("group:p:bot:g1", "alice", persona="other"), group)
        )
        self.assertFalse(
            same_user_allowed(source("group:p:other:g1", "alice", bot="other"), group)
        )

    def test_other_view_cannot_mix_multiple_speakers(self):
        plugin = PerspectiveMemoryPlugin.__new__(PerspectiveMemoryPlugin)
        episodes = [
            {
                "id": 7,
                "role": "user",
                "speaker_id": "alice",
                "audience_key": "group:p:bot:g1",
            },
            {
                "id": 8,
                "role": "user",
                "speaker_id": "bob",
                "audience_key": "group:p:bot:g1",
            },
        ]
        changes = [
            {
                "action": "create",
                "kind": "other_view",
                "about_speaker_id": "alice",
                "about_audience_key": "group:p:bot:g1",
                "claim": "Alice likes the sea",
                "evidence_mode": "inferred",
                "evidence_ids": [7, 8],
            }
        ]
        self.assertEqual(plugin._validate_updates(changes, [], episodes), [])

    def test_direct_self_view_requires_bot_authored_evidence(self):
        plugin = PerspectiveMemoryPlugin.__new__(PerspectiveMemoryPlugin)
        change = {
            "action": "create",
            "kind": "self_view",
            "subject": "旅行",
            "claim": "她喜欢海边",
            "evidence_mode": "direct",
            "evidence_ids": [7],
        }
        user_episode = {
            "id": 7,
            "role": "user",
            "speaker_id": "alice",
            "audience_key": "dm:p:bot:alice",
        }
        self.assertEqual(plugin._validate_updates([change], [], [user_episode]), [])
        assistant_episode = {
            **user_episode,
            "id": 8,
            "role": "assistant",
            "speaker_id": "bot",
        }
        self.assertEqual(
            len(
                plugin._validate_updates(
                    [{**change, "evidence_ids": [8]}], [], [assistant_episode]
                )
            ),
            1,
        )

    def test_web_endpoints_match_scoped_page_bridge_routes(self):
        class FakeContext:
            def __init__(self):
                self.routes = []

            def register_web_api(self, path, _handler, methods, _description):
                self.routes.append((path, methods))

        plugin = PerspectiveMemoryPlugin.__new__(PerspectiveMemoryPlugin)
        plugin.context = FakeContext()
        plugin._register_api()
        self.assertEqual(len(plugin.context.routes), 18)
        self.assertEqual(
            {path.rsplit("/", 1)[1] for path, _ in plugin.context.routes},
            {
                "snapshot",
                "episodes",
                "versions",
                "edit",
                "restore",
                "settings",
                "run",
                "memories",
                "graph",
                "episode",
                "detail",
                "save",
                "diagnose",
                "injections",
                "index",
                "import",
                "living-source",
                "import-status",
            },
        )
        self.assertTrue(
            all(
                path.startswith("/astrbot_plugin_perspective_memory/page/")
                for path, _methods in plugin.context.routes
            )
        )

    def test_same_group_does_not_show_another_speakers_impression(self):
        evidence = {
            "id": 7,
            "session_id": "p:group:g1",
            "cid": "",
            "platform": "p",
            "bot_id": "bot",
            "user_id": "alice",
            "persona_id": "girl",
            "audience_key": "group:p:bot:g1",
            "speaker_id": "alice",
            "speaker_name": "Alice",
            "role": "user",
            "content": "我喜歡海边",
            "created_at": 1.0,
        }
        opinion = {
            "id": "opinion-1",
            "kind": "other_view",
            "subject": "旅行",
            "claim": "Alice喜欢海边",
            "evidence_mode": "direct",
            "confidence": 1.0,
            "is_core": False,
            "updated_at": 1.0,
            "evidence_ids": [7],
            "audience_keys": ["group:p:bot:g1|alice"],
        }
        plugin = PerspectiveMemoryPlugin.__new__(PerspectiveMemoryPlugin)
        plugin.store = FakeRetrievalStore(opinion, evidence)
        plugin._setting = lambda key: {
            "share_self": False,
            "share_other": False,
            "share_raw": False,
            "share_same_user": False,
            "core_limit": 8,
            "impressions": True,
            "embedding_provider": "",
            "rerank_provider": "",
        }[key]
        base = {
            "session_id": "p:group:g1",
            "scope": "group",
            "platform": "p",
            "bot_id": "bot",
            "group_id": "g1",
            "persona_id": "girl",
        }
        hidden = asyncio.run(
            plugin.compose_context(
                query="海边", session_context={**base, "user_id": "bob"}
            )
        )
        visible = asyncio.run(
            plugin.compose_context(
                query="海边", session_context={**base, "user_id": "alice"}
            )
        )
        self.assertEqual(hidden, "")
        self.assertIn("Alice喜欢海边", visible)
        self.assertIn("\n", visible)
        self.assertNotIn("\\n", visible)

    def make_nightly_plugin(self, reply_factory):
        temp = tempfile.TemporaryDirectory()
        store = MemoryStore(Path(temp.name) / "memory.sqlite3")
        content = "我喜欢海边和安静的散步。" * 500
        eid = store.record_episode(
            {
                "event_key": "p:private:alice-734:msg-987:user",
                "persona_id": "girl",
                "persona_name": "香夜梨",
                "session_id": "p:private:alice-734",
                "audience_key": "dm:p:bot-456:alice-734",
                "scope": "private",
                "platform": "p",
                "user_id": "alice-734",
                "bot_id": "bot-456",
                "speaker_id": "alice-734",
                "speaker_name": "Alice Nick",
                "role": "user",
                "content": content,
                "created_at": 1_700_000_000.0,
                "source": "fake",
            }
        )
        plugin = PerspectiveMemoryPlugin.__new__(PerspectiveMemoryPlugin)
        plugin.store = store
        plugin.context = FakeNightContext(reply_factory)
        plugin._batch_lock = asyncio.Lock()
        plugin._privacy_salt = "offline-test-secret"
        plugin._setting = lambda key: {
            "batch_chars": 5000,
            "impressions": True,
            "embedding_provider": "",
            "core_limit": 8,
        }[key]
        return temp, plugin, eid, content

    def test_nightly_passes_pseudonymous_bounded_prompt_and_persists_evidence(self):
        def reply(prompt):
            payload = json.loads(prompt)
            episode = payload["episodes"][0]
            update = {
                "action": "create",
                "kind": "other_view",
                "subject": "散步",
                "about_speaker_id": episode["speaker_id"],
                "about_audience_key": episode["audience_key"],
                "claim": "對方喜歡海邊和安靜散步",
                "evidence_mode": "direct",
                "confidence": 1,
                "is_core": False,
                "evidence_ids": [episode["id"]],
                "reason": "原話依據",
            }
            return json.dumps({"updates": [update]}, ensure_ascii=False)

        temp, plugin, eid, original = self.make_nightly_plugin(reply)
        try:
            result = asyncio.run(plugin.run_nightly())
            self.assertTrue(result["ok"])
            self.assertEqual(plugin.context.calls, 1)
            self.assertLessEqual(len(plugin.context.prompt), 5000)
            for secret in ("alice-734", "bot-456", "msg-987", "Alice Nick"):
                self.assertNotIn(secret, plugin.context.prompt)
            opinion = plugin.store.opinions("girl")[0]
            self.assertEqual(opinion["evidence_ids"], [eid])
            self.assertEqual(
                opinion["audience_keys"], ["dm:p:bot-456:alice-734|alice-734"]
            )
            self.assertEqual(
                len(plugin.store.evidence([eid])[0]["content"]), len(original)
            )
            self.assertEqual(plugin.store.pending_personas(), [])
        finally:
            plugin.store.close()
            temp.cleanup()

    def test_invalid_nightly_json_keeps_episodes_pending(self):
        temp, plugin, _eid, _content = self.make_nightly_plugin(
            lambda _prompt: "not-json"
        )
        try:
            result = asyncio.run(plugin.run_nightly())
            self.assertFalse(result["ok"])
            self.assertEqual(plugin.store.pending("girl")[1], 0)
        finally:
            plugin.store.close()
            temp.cleanup()


if __name__ == "__main__":
    unittest.main()
