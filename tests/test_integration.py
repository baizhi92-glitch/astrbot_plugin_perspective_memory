"""End-to-end simulations. No live AstrBot, platform, or paid provider."""

import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from test_logic import FakeNightContext, PerspectiveMemoryPlugin

# isort: split
from astrbot_plugin_perspective_memory import main
from astrbot_plugin_perspective_memory.reflection import (
    ReflectionError,
    parse_updates,
    validate,
)
from astrbot_plugin_perspective_memory.store import ConcurrentEdit


class Event:
    def __init__(
        self,
        group="g",
        user="alice",
        mid="q1",
        cid="c1",
        persona="香夜梨",
        text="我喜欢海边",
    ):
        self.data = {"_trace_persona_id": persona, "perspective_cid": cid}
        self.unified_msg_origin = "p:group:" + group if group else "p:private:" + user
        self.group = group
        self.user = user
        self.text = text
        self.message_obj = SimpleNamespace(message_id=mid, raw_message={})
        self.reply()

    def reply(self, text="我喜欢海边的晚霞", kind="LLM_RESULT", chunk=None):
        self.output = SimpleNamespace(
            get_plain_text=lambda: text,
            result_content_type=SimpleNamespace(name=kind),
            type=chunk,
        )

    def get_result(self):
        return self.output

    def is_private_chat(self):
        return not self.group

    def get_group_id(self):
        return self.group

    def get_sender_id(self):
        return self.user

    def get_self_id(self):
        return "b1"

    def get_sender_name(self):
        return "虚构名字"

    def get_message_str(self):
        return self.text

    def get_platform_name(self):
        return "fake"

    def get_platform_id(self):
        return "p"

    def get_extra(self, key, default=None):
        return self.data.get(key, default)

    def set_extra(self, key, value):
        self.data[key] = value

    def session(self, **kwargs):
        return {
            "persona_id": self.data["_trace_persona_id"],
            "platform": "p",
            "user_id": self.user,
            "scope": "group" if self.group else "private",
            "group_id": self.group,
            "bot_id": "b1",
            "session_id": self.unified_msg_origin,
            "cid": self.data["perspective_cid"],
            **kwargs,
        }


def candidate(e, own=False, **kwargs):
    fields = {
        "action": "create",
        "kind": "self_view" if own else "other_view",
        "evidence_ids": [e["id"]],
        "subject": "海边",
        "claim": "我享受傍晚" if own else "对方喜欢海景",
        "evidence_mode": "direct",
        "is_core": True,
        "confidence": 0.9,
        "reason": "从原话中确认",
    }
    if not own:
        fields.update(
            about_speaker_id=e["speaker_id"], about_audience_key=e["audience_key"]
        )
    return {**fields, **kwargs}


def reply(prompt):
    user, bot = json.loads(prompt)["episodes"]
    return json.dumps({"updates": [candidate(user), candidate(bot, True)]})


class FullFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ctx = FakeNightContext(reply)
        self.ctx.register_web_api = lambda *_args: None
        self.ctx.conversation_manager = SimpleNamespace(
            get_curr_conversation_id=AsyncMock(return_value="c1")
        )
        with patch.object(main.StarTools, "get_data_dir", return_value=self.temp.name):
            self.plugin = PerspectiveMemoryPlugin(self.ctx)
        self.store = self.plugin.store
        self.e = Event()

    async def asyncTearDown(self):
        await self.plugin.terminate()
        self.temp.cleanup()

    async def call(self, endpoint, data=None, query=None):
        req = SimpleNamespace(json=AsyncMock(return_value=data), query=query or {})
        with patch.object(main, "request", req):
            return await getattr(self.plugin, "api_" + endpoint)()

    async def recall(self, query="海边", **ctx):
        return await self.plugin.compose_context(
            query=query, session_context=self.e.session(**ctx)
        )

    async def ready(self):
        await self.plugin.after_message_sent(self.e)
        result = await self.plugin.run_nightly()
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(self.store.opinions()), 2)

    async def test_group_only_after_visible_reply_and_no_side_effects(self):
        req = SimpleNamespace(
            system_prompt="original", conversation=SimpleNamespace(cid="c1")
        )
        await self.plugin.on_llm_request(self.e, req)
        self.assertEqual(req.system_prompt, "original")
        self.assertEqual(self.store.episode_count(), 0)
        for kind, chunk in [
            ("STREAMING_RESULT", None),
            ("AGENT_RUNNER_ERROR", None),
            ("LLM_RESULT", "reasoning"),
            ("LLM_RESULT", "tool_call"),
        ]:
            self.e.reply("隐私", kind, chunk)
            await self.plugin.after_message_sent(self.e)
        self.assertEqual(self.store.episode_count(), 0)
        self.e.reply("可见文本", "STREAMING_FINISH")
        await self.plugin.on_stream_finish(self.e)
        await self.plugin.after_message_sent(self.e)
        self.assertEqual(
            [e["content"] for e in self.store.episodes()], ["可见文本", self.e.text]
        )
        self.assertEqual(self.ctx.calls, 0)

    async def test_unmentioned_group_messages_are_short_term_only(self):
        await self.plugin.on_group_message(self.e)
        self.assertEqual(self.store.episode_count(), 0)
        self.assertEqual(self.ctx.calls, 0)
        self.assertTrue(self.plugin._recent.rooms)

    async def test_fallback_and_synthetic(self):
        for _ in range(2):
            e = Event(mid="")
            await self.plugin.after_message_sent(e)
            await self.plugin.after_message_sent(e)
        self.assertEqual(self.store.episode_count(), 4)
        for key in ("_is_active_chat_synthetic", "autonomous_companion"):
            e = Event(mid=key)
            e.set_extra(key, True)
            await self.plugin.after_message_sent(e)
        await self.plugin.after_message_sent(Event(user="b1"))
        self.assertEqual(self.store.episode_count(), 4)

    async def test_private_prompt_excludes_current_turn(self):
        e = Event(group="")
        await self.plugin.on_private_message(e)
        req = SimpleNamespace(system_prompt="original")
        await self.plugin.on_llm_request(e, req)
        self.assertEqual(req.system_prompt, "original")
        self.assertFalse(self.plugin._injection_log[0]["injected"])
        await self.plugin.after_message_sent(e)
        self.assertEqual(self.store.episode_count(), 2)

    async def test_injection_panel_records_the_exact_system_prompt_append(self):
        await self.ready()
        req = SimpleNamespace(
            system_prompt="base prompt",
            conversation=SimpleNamespace(cid="c1"),
        )
        await self.plugin.on_llm_request(self.e, req)
        logged = self.plugin._injection_log[0]
        self.assertTrue(logged["injected"])
        self.assertEqual(req.system_prompt, "base prompt" + logged["injected_text"])
        self.assertIn("【爱：天空覆层的观测者：核心记忆", logged["injected_text"])
        self.assertGreater(logged["appended_chars"], logged["chars"])
        panel = await self.call("injections", query={"persona": "香夜梨"})
        self.assertTrue(panel["items"][0]["injected"])
        self.assertEqual(panel["items"][0]["injected_text"], logged["injected_text"])
        self.assertEqual(panel["items"][0]["query"], self.e.text)

    async def test_persona_prompt_guides_memory_and_impression_consolidation(self):
        self.fields = {}
        self.ctx.persona_manager = SimpleNamespace(
            personas_v3=[
                {"name": "香夜梨", "prompt": "人格标记：会珍惜安静的海风。"}
            ]
        )
        await self.plugin.after_message_sent(self.e)
        episode = self.store.evidence([1], identity_only=True)[0]
        scope = tuple(
            episode[key]
            for key in (
                "persona_id",
                "platform",
                "bot_id",
                "audience_key",
                "user_id",
                "session_id",
                "cid",
            )
        )
        await self.plugin._reflect_memory(scope)
        self.assertIn("人格标记：会珍惜安静的海风。", self.ctx.system_prompt)
        self.assertIn("人格的在意之处", self.ctx.system_prompt)
        await self.plugin.run_nightly()
        self.assertIn("人格标记：会珍惜安静的海风。", self.ctx.system_prompt)
        self.assertIn("人格的在意之处", self.ctx.system_prompt)

    async def test_one_topic_keeps_bot_and_multiple_people_views_together(self):
        await self.plugin.after_message_sent(self.e)
        await self.plugin.after_message_sent(
            Event(user="bob", mid="other-speaker", text="我觉得《月夜》很温暖")
        )
        episodes = self.store.episodes(limit=20)
        alice = next(e for e in episodes if e["role"] == "user" and e["user_id"] == "alice")
        alice_bot = next(e for e in episodes if e["role"] == "assistant" and e["user_id"] == "alice")
        bob = next(e for e in episodes if e["role"] == "user" and e["user_id"] == "bob")
        updates = [
            candidate(alice, subject="《月夜》", claim="Alice觉得画面安静"),
            candidate(bob, subject="《月夜》", claim="Bob觉得画面温暖"),
            candidate(alice_bot, own=True, subject="《月夜》", claim="她逐渐喜欢画里的留白"),
        ]
        clean = validate(updates, [], episodes)
        self.assertEqual(len(clean), 3)
        self.store.commit_batch("香夜梨", max(e["id"] for e in episodes), clean)
        snapshot = await self.call("snapshot")
        opinions = [o for o in snapshot["opinions"] if o["subject"] == "《月夜》"]
        self.assertEqual(len(opinions), 3)
        self.assertEqual(len({o["topic_ref"] for o in opinions}), 1)
        self.assertEqual(len({o["speaker_ref"] for o in opinions}), 3)
        self.assertEqual({o["kind"] for o in opinions}, {"self_view", "other_view"})
        by_id = {e["id"]: e for e in episodes}
        for opinion in opinions:
            source = by_id[opinion["evidence_id"]]
            self.assertEqual(opinion["evidence_preview"], source["content"])
            self.assertEqual(
                opinion["evidence_speaker_name"],
                "她" if source["role"] == "assistant" else source["speaker_name"],
            )
        self.assertEqual(
            {o["viewpoint_label"] for o in opinions if o["kind"] == "other_view"},
            {"虚构名字 · lice", "虚构名字 · bob"},
        )
        other_instance = self.store.record_episode(
            {
                "event_key": "other-instance-view",
                "persona_id": "香夜梨",
                "persona_name": "香夜梨",
                "session_id": "p2:private:alice",
                "audience_key": "dm:p2:b2:alice",
                "scope": "private",
                "platform": "p2",
                "user_id": "alice",
                "bot_id": "b2",
                "speaker_id": "alice",
                "speaker_name": "Alice",
                "role": "user",
                "content": "另一实例也谈到《月夜》",
                "created_at": 9.0,
                "source": "fake",
            }
        )
        self.store.commit_batch(
            "香夜梨",
            other_instance,
            [candidate(self.store.evidence([other_instance])[0], subject="《月夜》", claim="另一个实例中的看法")],
        )
        snapshot = await self.call("snapshot")
        same_subject = [o for o in snapshot["opinions"] if o["subject"] == "《月夜》"]
        self.assertEqual(len({o["topic_ref"] for o in same_subject}), 2)

    async def test_person_graph_profile_merges_real_user_across_sessions(self):
        self.store.set_settings({"impressions": False})
        events = [
            Event(group="", user="alice", mid="profile-1", cid="profile-c1", text="我喜欢这幅画"),
            Event(group="", user="alice", mid="profile-2", cid="profile-c2", text="这幅画让我想到海风"),
        ]
        for event in events:
            await self.plugin.after_message_sent(event)
        for source_id, claim in ((1, "她喜欢画中的留白"), (3, "她把画和海风联系起来")):
            self.store.manual_memory(
                source_id,
                {
                    "kind": "preference",
                    "subject": "画作印象",
                    "claim": claim,
                    "tags": ["画"],
                    "importance": 0.6,
                    "confidence": 0.9,
                    "state": "open",
                    "event_date": "",
                    "expires_at": "",
                    "reason": "原话依据",
                    "core_policy": "auto",
                },
            )
        graph = await self.call("graph", query={"category": "all"})
        people = [node for node in graph["nodes"] if node["type"] == "person"]
        self.assertEqual(len(people), 1)
        self.assertEqual(people[0]["conversation_count"], 2)
        self.assertEqual(people[0]["related_count"], 2)
        self.assertEqual(len(people[0]["highlights"]), 2)
        self.assertEqual(len(people[0]["quotes"]), 2)
        self.assertEqual(people[0]["ref"], 3)
        self.assertEqual(people[0]["person_ref"], 1)
        person_records = await self.call(
            "memories", query={"person_ref": "1", "all": "1"}
        )
        self.assertEqual(person_records["total"], 2)
        self.assertEqual(
            len({(item["session_id"], item["cid"]) for item in person_records["items"]}),
            2,
        )

    async def test_memory_api_all_means_every_session_and_every_record(self):
        self.store.set_settings({"impressions": False})
        for i in range(36):
            session_no = i // 12
            source_id = self.store.record_episode(
                {
                    "event_key": f"complete-list-{i}",
                    "persona_id": "香夜梨",
                    "persona_name": "香夜梨",
                    "session_id": f"p:private:alice-{session_no}",
                    "cid": f"c{session_no}",
                    "audience_key": "dm:p:b1:alice",
                    "scope": "private",
                    "platform": "p",
                    "user_id": "alice",
                    "bot_id": "b1",
                    "speaker_id": "alice",
                    "speaker_name": "Alice",
                    "role": "user",
                    "content": f"支持记忆全集列表 {i}",
                    "created_at": 1000 + i,
                }
            )
            self.store.manual_memory(
                source_id,
                {
                    "kind": "fact",
                    "subject": f"全量条目 {i}",
                    "claim": f"跨会话记忆 {i}",
                    "tags": [],
                    "importance": 0.5,
                    "confidence": 1.0,
                    "state": "open",
                    "event_date": "",
                    "expires_at": "",
                    "reason": "离线测试",
                    "core_policy": "auto",
                },
            )

        ordinary = await self.call("memories", query={"persona": "香夜梨"})
        complete = await self.call(
            "memories", query={"persona": "香夜梨", "all": "1"}
        )
        self.assertEqual(len(ordinary["items"]), 30)
        self.assertEqual((len(complete["items"]), complete["total"]), (36, 36))
        self.assertEqual(len({item["session_id"] for item in complete["items"]}), 3)

    async def test_companion_graph_node_requires_both_plugins_enabled(self):
        companion = SimpleNamespace(
            config={"perspective_memory_integration": True},
            memory_bridge=lambda *_args, **_kwargs: None,
        )
        metadata = SimpleNamespace(activated=True, initialized=True, star_cls=companion)
        self.ctx.get_registered_star = lambda name: (
            metadata if name == "astrbot_plugin_autonomous_companion" else None
        )
        graph = await self.call("graph")
        node = next(n for n in graph["nodes"] if n["type"] == "companion")
        self.assertEqual(node["label"], "我只在乎你")
        self.assertEqual(node["linked_sources"], 0)
        self.assertIn("当前图谱筛选范围内还没有", node["text"])
        source_id = await self.plugin.record(
            role="user",
            content="我在伴侣互动里提到《月夜》画作。",
            scope="private",
            session_id="p:private:alice",
            platform="p",
            message_id="companion-user-origin",
            metadata={
                "bot_id": "b1",
                "user_id": "alice",
                "persona_id": "香夜梨",
                "cid": "companion-cid",
                "turn_key": "companion-turn-1",
            },
        )
        await self.plugin.perspective_memory.for_conversation(
            "companion-cid"
        ).record_visible_turn(
            role="assistant",
            content="我也觉得《月夜》的留白很有意思。",
            scope="private",
            session_id="p:private:alice",
            platform="p",
            message_id="companion-assistant-origin",
            metadata={
                "bot_id": "b1",
                "user_id": "alice",
                "persona_id": "香夜梨",
                "turn_key": "companion-turn-1",
            },
        )
        other_source_id = await self.plugin.record(
            role="user",
            content="另一个用户的私聊内容不应混入当前关系。",
            scope="private",
            session_id="p:private:bob",
            platform="p",
            message_id="other-private-user",
            metadata={
                "bot_id": "b1",
                "user_id": "bob",
                "persona_id": "香夜梨",
                "cid": "other-private-cid",
                "turn_key": "other-private-turn",
            },
        )
        other_reply_id = await self.plugin.perspective_memory.for_conversation(
            "other-private-cid"
        ).record_visible_turn(
            role="assistant",
            content="另一位用户的伴侣私聊回复。",
            scope="private",
            session_id="p:private:bob",
            platform="p",
            message_id="other-private-assistant",
            metadata={
                "bot_id": "b1",
                "user_id": "bob",
                "persona_id": "香夜梨",
                "turn_key": "other-private-turn",
            },
        )
        self.store.manual_memory(
            source_id,
            {
                "kind": "event",
                "subject": "伴侣互动经历",
                "claim": "她在伴侣互动中提到《月夜》画作。",
                "tags": ["画作"],
                "importance": 0.6,
                "confidence": 0.95,
                "state": "open",
                "event_date": "",
                "expires_at": "",
                "reason": "联动原话",
                "core_policy": "auto",
            },
        )
        linked = await self.call("graph")
        linked_node = next(n for n in linked["nodes"] if n["type"] == "companion")
        self.assertEqual(linked_node["linked_sources"], 1)
        self.assertEqual(linked_node["linked_interactions"], 1)
        self.assertEqual(linked_node["linked_people"], 1)
        self.assertEqual(linked_node["linked_records"], 1)
        self.assertTrue(any(edge["type"] == "companion" for edge in linked["edges"]))
        self.assertTrue(any(edge["type"] == "companion_turn" for edge in linked["edges"]))
        self.assertTrue(any(edge["type"] == "companion_person" for edge in linked["edges"]))
        self.assertTrue(any(edge["type"] == "companion_memory" for edge in linked["edges"]))
        self.assertNotIn(
            f"source:{other_reply_id}",
            {node["id"] for node in linked["nodes"]},
        )
        scoped = await self.call("graph", query={"ref": str(other_source_id)})
        scoped_hub = next(n for n in scoped["nodes"] if n["type"] == "companion")
        self.assertEqual(scoped_hub["linked_interactions"], 1)
        self.assertIn(f"source:{other_reply_id}", {n["id"] for n in scoped["nodes"]})
        scoped_person = next(n for n in scoped["nodes"] if n["type"] == "person")
        self.assertIn("另一个用户的私聊内容", scoped_person["quotes"][0]["text"])
        companion.config["perspective_memory_integration"] = False
        disabled = await self.call("graph")
        self.assertFalse(any(n["type"] == "companion" for n in disabled["nodes"]))

    async def test_sharing_matrix(self):
        await self.ready()
        words = ["我享受傍晚", "对方喜欢海景", "我喜欢海边"]
        self.assertIn("她明确表达过", await self.recall())
        self.assertIn("对方明确说过", await self.recall())
        self.assertIn("我享受傍晚", await self.recall("完全无关"))
        for mask in range(8):
            self.store.set_settings(
                {
                    k: bool(mask & (1 << i))
                    for i, k in enumerate(("share_self", "share_other", "share_raw"))
                }
            )
            for extra, allowed in [
                ({}, 7),
                ({"cid": "c2"}, mask),
                ({"user_id": "bob"}, mask & 1),
                (
                    {
                        "scope": "private",
                        "session_id": "p:private:alice",
                        "group_id": "",
                    },
                    mask & 1,
                ),
                ({"session_id": "p:group:else", "group_id": "else"}, mask & 1),
                ({"persona_id": "other"}, 0),
                ({"bot_id": "b2"}, 0),
                ({"user_id": ""}, 0),
                ({"session_id": "other:group:g"}, 0),
            ]:
                text = await self.recall(**extra)
                for i, phrase in enumerate(words):
                    self.assertEqual(
                        phrase in text,
                        bool(allowed & (1 << i)),
                        (mask, extra, phrase, text),
                    )

    async def test_persona_batches_and_bad_result_isolation(self):
        await self.plugin.after_message_sent(self.e)
        await self.plugin.after_message_sent(
            Event(group="g2", mid="2", text="另一会话")
        )
        await self.plugin.after_message_sent(
            Event(persona="另一人格", mid="3", text="其他人格")
        )
        seen = []

        def factory(prompt):
            rows = json.loads(prompt)["episodes"]
            seen.append(len(rows))
            return "{}" if len(rows) == 4 else '{"updates":[]}'

        self.ctx.reply_factory = factory
        out = await self.plugin.run_nightly()
        self.assertFalse(out["ok"])
        self.assertEqual(sorted(seen), [2, 4])
        self.assertEqual(self.store.pending_personas(), ["香夜梨"])
        self.assertEqual(self.ctx.calls, 2)

    async def test_invalid_impression_is_skipped_without_blocking_valid_updates(self):
        await self.plugin.after_message_sent(self.e)
        def factory(prompt):
            a, b = json.loads(prompt)["episodes"]
            return json.dumps({"updates": [candidate(b, True), candidate(a, about_speaker_id="forged")]})

        self.ctx.reply_factory = factory
        result = await self.plugin.run_nightly()
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(self.store.opinions()), 1)
        self.assertEqual(self.store.pending_personas(), [])

    async def test_manual_policy_and_versions(self):
        await self.ready()
        snap = await self.call("snapshot")
        self.assertNotIn("episodes", snap)
        item = next(o for o in snap["opinions"] if o["kind"] == "other_view")
        self.assertIn("虚构名字", item["partner"])
        oid = item["id"]
        self.assertTrue(
            (
                await self.call(
                    "edit", {**item, "core_policy": "excluded", "reason": "手动排除"}
                )
            )["ok"]
        )
        self.assertFalse((await self.call("edit", item))["ok"])
        await self.plugin.after_message_sent(Event(mid="s2", text="我现在喜欢山"))

        def revise(prompt):
            batch = json.loads(prompt)
            self.assertTrue(
                any(
                    i["id"] == oid and i["prior_excerpt"]["content"] == "我喜欢海边"
                    for i in batch["current_opinions"]
                )
            )
            r = candidate(
                batch["episodes"][0], claim="现在喜欢山", action="revise", id=oid
            )
            return json.dumps({"updates": [r]})

        self.ctx.reply_factory = revise
        self.assertTrue((await self.plugin.run_nightly())["ok"])
        current = self.store.opinion(oid)
        self.assertFalse(current["is_core"])
        self.assertEqual(current["evidence_ids"], [1, 3])
        graph = await self.call("graph", query={"category": "direct"})
        self.assertEqual(
            {
                (edge["type"], edge["target"])
                for edge in graph["edges"]
                if edge["source"] == "view:" + oid
                and edge["type"] in ("previous", "evidence")
            },
            {("previous", "source:1"), ("evidence", "source:3")},
        )
        self.assertTrue(
            any(
                edge["source"] == "view:" + oid and edge["type"] == "about_person"
                for edge in graph["edges"]
            )
        )
        self.assertEqual(
            (await self.call("detail", query={"id": oid}))["item"]["superseded"], [1]
        )
        versions = await self.call("versions", query={"id": oid})
        self.assertEqual(len(versions["evidence"]), 2)
        self.assertEqual(len(versions["versions"]), 2)
        payload = {
            "id": oid,
            "version_id": versions["versions"][-1]["id"],
            "updated_at": current["updated_at"],
        }
        self.assertTrue((await self.call("restore", payload))["ok"])
        self.assertFalse((await self.call("restore", payload))["ok"])
        restored = self.store.opinion(oid)
        self.assertTrue(restored["is_core"])
        self.assertEqual(self.store.suppressed_sources(restored), [])
        self.assertEqual(restored["claim"], item["claim"])
        self.assertTrue(
            (await self.call("edit", {**restored, "status": "retracted"}))["ok"]
        )
        self.assertNotIn(restored["claim"], await self.recall())
        self.assertEqual(self.store.episode_count(), 4)

    async def test_graph_boundaries_and_provenance(self):
        await self.ready()
        for num, ctx in enumerate(
            [{"user": "eva"}, {"cid": "c2"}, {"group": ""}, {"persona": "另一人格"}], 1
        ):
            await self.plugin.after_message_sent(Event(**ctx, mid="u" + str(num)))
            self.assertTrue((await self.plugin.run_nightly())["ok"])
        self.store.set_settings(
            {"share_other": True, "share_raw": True, "share_self": True}
        )
        result = await self.call("graph")
        nodes = {n["id"]: n for n in result["nodes"]}
        people = [n for n in nodes.values() if n["type"] == "person"]
        self.assertEqual(len(people), 3)
        self.assertEqual({n["role"] for n in people}, {"user"})
        self.assertEqual(sum(n["conversation_count"] for n in people), 5)
        self.assertEqual(len({n["label"] for n in people}), 1)  # Same person stays linked across sessions.
        self.assertEqual(
            sum(n["type"] == "source" and n["role"] == "assistant" for n in nodes.values()), 5
        )
        self.assertEqual(sum(e["type"] == "reply" for e in result["edges"]), 5)
        self.assertEqual(sum(e["type"] == "speaker" for e in result["edges"]), 5)
        self.assertEqual(len({n["scope"] for n in nodes.values()}), 5)
        for e in result["edges"]:
            if e["type"] not in {"speaker", "about_person"}:
                self.assertEqual(nodes[e["source"]]["scope"], nodes[e["target"]]["scope"])
        selected = await self.call("graph", query={"ref": "1", "category": "direct"})
        self.assertEqual(selected["total"], 1)
        self.assertEqual(
            [n["episode_id"] for n in selected["nodes"] if n["type"] == "source"], [1]
        )
        self.assertEqual(
            (await self.call("graph", query={"persona": "另一人格", "ref": "1"}))[
                "nodes"
            ],
            [],
        )
        self.assertEqual(
            (await self.call("graph", query={"ref": "12345678"}))["nodes"], []
        )
        for bad in ("-2", "²", "8" * 1000):
            self.assertFalse((await self.call("graph", query={"ref": bad}))["ok"])
            self.assertFalse((await self.call("episode", query={"id": bad}))["ok"])
        self.assertEqual(
            (await self.call("episode", query={"id": "1"}))["paired"]["id"], 2
        )
        direct = next(n for n in selected["nodes"] if n["type"] == "view")
        oid = direct["id"].split(":")[1]
        self.store.db.execute(
            "UPDATE opinions SET evidence_ids='[1,3]' WHERE id=?", (oid,)
        )
        self.assertEqual(
            (await self.call("graph", query={"ref": "1", "category": "direct"}))[
                "nodes"
            ],
            [],
        )
        self.store.set_settings({"impressions": False})
        raw = await self.call("graph", query={"ref": "1", "category": "raw"})
        self.assertEqual(raw["category"], "raw")
        self.assertEqual(raw["total"], 2)
        self.assertFalse(
            (await self.call("graph", query={"category": "self"}))["nodes"]
        )
        self.assertEqual(self.ctx.calls, 5)

    async def test_graph_loads_full_scope_and_keeps_anchor_and_inactive_rules(self):
        self.assertEqual((await self.call("graph"))["nodes"], [])
        await self.plugin.after_message_sent(self.e)
        ids = []
        for i in range(28):
            r = await self.call(
                "save",
                {
                    "subject": f"海风 {i}",
                    "claim": f"第{i}个海边约定",
                    "source_id": 1,
                    "kind": "event",
                    "tags": ["晚霞", "海风"],
                    "core_policy": "pinned" if i == 1 else "auto",
                    "expires_at": "2000-01-01" if i == 2 else "",
                },
            )
            self.assertTrue(r["ok"], r)
            ids.append(r["id"])
        old = self.store.memory(ids[0])
        self.store.change_memory(old["id"], old["updated_at"], {"status": "archived"})
        first = await self.call("graph")
        second = await self.call("graph", query={"offset": str(first["limit"])})
        self.assertFalse(first["has_next"])
        self.assertFalse(second["has_next"])
        self.assertEqual(first["total"], 26)
        one, two = (
            {n["id"][7:] for n in p["nodes"] if n["type"] == "memory"}
            for p in [first, second]
        )
        self.assertEqual(one, two)
        self.assertEqual(one, set(ids) - {ids[0], ids[2]})
        self.assertEqual(first["limit"], first["total"])
        self.assertEqual(
            (await self.call("graph", query={"category": "ordinary"}))["total"], 25
        )
        self.assertEqual(
            (await self.call("graph", query={"category": "core"}))["total"], 1
        )
        key = "memory:" + next(iter(two))
        local = await self.call("graph", query={"focus": key})
        self.assertEqual(local["nodes"][0]["id"], key)
        wrong = await self.call("graph", query={"persona": "另一人格", "focus": key})
        self.assertEqual((wrong["nodes"], wrong["focus_label"]), ([], ""))
        self.assertLess(len(local["edges"]), 100)
        self.assertEqual(
            (await self.call("graph", query={"focus": "memory:" + ids[0]}))["nodes"], []
        )
        m = self.store.memory(ids[-1])
        self.store.change_memory(m["id"], m["updated_at"], {"claim": "修订后的约定"})
        revised = await self.call("graph", query={"q": "修订后的约定"})
        self.assertIn("previous", {edge["type"] for edge in revised["edges"]})
        self.assertEqual(revised["nodes"][0]["prior_claim"], m["claim"])
        self.assertEqual(self.ctx.calls, 0)

    async def test_graph_keeps_memory_sources_compact_and_raw_view_includes_all_sessions(self):
        await self.plugin.after_message_sent(self.e)
        saved = await self.call(
            "save",
            {
                "subject": "海风约定",
                "claim": "周末去海边散步。",
                "source_id": 1,
                "kind": "event",
                "tags": ["海边"],
                "core_policy": "auto",
            },
        )
        self.assertTrue(saved["ok"])
        for i in (2, 3):
            event = Event(
                group="",
                user=f"person-{i}",
                mid=f"only-raw-{i}",
                cid=f"session-{i}",
                text="今晚想听海浪。",
            )
            event.get_sender_name = lambda: "同名对话方"
            await self.plugin.after_message_sent(event)

        graph = await self.call("graph", query={"category": "all"})
        nodes = graph["nodes"]
        by_id = {n["id"]: n for n in nodes}
        self.assertEqual(graph["counts"]["memories"], 1)
        self.assertEqual(graph["counts"]["sources"], 1)
        self.assertEqual(graph["counts"]["sessions"], 1)
        self.assertEqual(graph["total"], 1)
        raw = await self.call("graph", query={"category": "raw"})
        self.assertEqual(raw["counts"]["sources"], 6)
        self.assertEqual(raw["counts"]["sessions"], 3)
        self.assertEqual(
            len({n["scope"] for n in nodes if n["type"] == "person"}), 1
        )
        self.assertEqual(
            sum(n["type"] == "source" and n["role"] == "assistant" for n in nodes), 0
        )
        self.assertTrue(
            all(
                by_id[e["source"]]["scope"] == by_id[e["target"]]["scope"]
                for e in graph["edges"]
            )
        )

    async def test_privacy_of_model_errors(self):
        await self.plugin.after_message_sent(self.e)
        self.ctx.llm_generate = AsyncMock(side_effect=RuntimeError("test-secret"))
        out = await self.plugin.run_nightly()
        self.assertFalse(out["ok"])
        self.assertNotIn("test-secret", str(out) + str(self.store.run_status()))

    async def test_conflict_keeps_edited_version(self):
        await self.ready()
        old = self.store.opinions()[0]
        self.store.save_manual({**old, "claim": "更新后的版本"})
        with self.assertRaises(ConcurrentEdit):
            self.store.commit_batch(
                "香夜梨",
                5,
                [{**old, "action": "revise", "expected_at": old["updated_at"]}],
            )
        self.assertEqual(self.store.opinion(old["id"])["claim"], "更新后的版本")
        self.assertEqual(self.store.pending("香夜梨")[1], 2)

    async def test_companion_bound_bridge(self):
        self.e = Event(group="")
        await self.plugin.on_private_message(self.e)
        bridge = self.plugin.perspective_memory.for_conversation("c1")
        self.assertEqual(bridge.api_version, 1)
        self.assertFalse(hasattr(bridge, "owner"))
        for _ in range(2):
            await bridge.record_visible_turn(
                role="assistant",
                content="海边有晚霞",
                scope="private",
                session_id=self.e.unified_msg_origin,
                platform="fake",
                user_id="alice",
                message_id="delivery-1",
                metadata={"bot_id": "b1", "persona_id": "香夜梨"},
            )
        self.assertEqual(self.store.episode_count(), 2)
        self.assertEqual(self.store.opinions(), [])
        self.assertIn(
            "海边有晚霞",
            await bridge.compose_context(
                query="海边", session_context=self.e.session()
            ),
        )
        self.assertNotIn("海边有晚霞", await self.recall(cid="c2"))

    async def test_api_validation_and_lifecycle(self):
        await self.plugin.initialize()
        for field, bad in [
            ("share_self", "true"),
            ("night", 1),
            ("hour", 24),
            ("batch_chars", 400),
            ("core_limit", True),
        ]:
            self.assertFalse(
                (await self.call("settings", {**main.DEFAULTS, field: bad}))["ok"]
            )
        self.assertTrue(
            (await self.call("settings", {**main.DEFAULTS, "night": False}))["ok"]
        )
        self.assertFalse((await self.call("run", {}))["ok"])
        await self.plugin.after_message_sent(self.e)
        async with self.plugin._batch_lock:
            self.assertFalse((await self.plugin.run_nightly())["ok"])
        self.assertEqual(self.ctx.calls, 0)
        self.assertTrue((await self.call("run", {"confirm": True}))["ok"])
        data = await self.call(
            "episodes", query={"persona_id": "香夜梨", "q": "海边", "offset": "0"}
        )
        self.assertEqual(data["total"], 2)


class SchemaTests(unittest.TestCase):
    def test_default_memory_schedule_batches_less_often(self):
        self.assertEqual(main.DEFAULTS["memory_turns"], 20)
        self.assertEqual(main.DEFAULTS["memory_idle_minutes"], 240)

    def test_parse_strict(self):
        self.assertEqual(parse_updates('```json\n{"updates":[]}\n```'), [])
        for value in ["{}", "not json", '{"updates":null}', '[{"updates":[]}]']:
            with self.assertRaises(ReflectionError):
                parse_updates(value)

    def test_inference_limits(self):
        e = {"id": 1, "audience_key": "a", "speaker_id": "u", "role": "user"}
        a = validate([candidate(e, evidence_mode="inferred")], [], [e])[0]
        self.assertFalse(a["is_core"])
        self.assertEqual(a["confidence"], 0.65)
