"""Regression scenarios for independently retrievable memories."""

import json
import tempfile
import time
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from test_integration import Event, candidate
from test_logic import FakeNightContext, PerspectiveMemoryPlugin

# isort: split
from astrbot_plugin_perspective_memory import main
from astrbot_plugin_perspective_memory.retrieval import time_range


def record(e, **fields):
    return dict(
        {
            "action": "create",
            "kind": "fact",
            "subject": "现居城市",
            "slot": "现居地",
            "claim": e["content"],
            "quote": e["content"],
            "state": "open",
            "event_date": "",
            "importance": 0.9,
            "confidence": 0.95,
            "evidence_ids": [e["id"]],
            "reason": "本人明确说明",
            "tags": ["住址", "居住"],
        },
        **fields,
    )


class MemoryFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ctx = FakeNightContext(self.reply)
        self.ctx.register_web_api = lambda *_: None
        with patch.object(main.StarTools, "get_data_dir", return_value=self.temp.name):
            self.plugin = PerspectiveMemoryPlugin(self.ctx)
        self.store = self.plugin.store
        self.store.set_settings({"impressions": False})
        self.seq = 0

    async def asyncTearDown(self):
        await self.plugin.terminate()
        self.temp.cleanup()

    def reply(self, prompt):
        p = json.loads(prompt)
        self.assertFalse(p["current_opinions"])
        return json.dumps({"memories": [record(p["episodes"][0], **self.fields)]})

    async def tell(self, text, **fields):
        self.seq += 1
        self.fields = fields
        self.event = Event(text=text, mid=str(self.seq))
        self.event.reply("我知道了。")
        await self.plugin.after_message_sent(self.event)
        result = await self.plugin.run_memories()
        self.assertTrue(result["ok"], result)

    def records(self):
        return self.store.prior_memories(
            [("香夜梨", "p", "b1", "group:p:b1:g", "alice", "p:group:g", "c1")]
        )

    async def ask(self, text, **ctx):
        return await self.plugin.compose_context(
            query=text, session_context=self.event.session(**ctx)
        )

    async def test_session_memory_batch_updates_before_night(self):
        self.store.set_settings({"memory_turns": 1, "memory_idle_minutes": 0})
        self.fields = {}
        self.event = Event(text="我喜欢安静的海边", mid="auto-memory")
        self.event.reply("我记下了。")
        await self.plugin.after_message_sent(self.event)
        source = self.store.evidence([1], identity_only=True)[0]
        scope = tuple(
            source[key]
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

        self.assertEqual(
            self.store.ready_memory_sessions(1, 0),
            [scope],
        )
        episodes, cursor = self.store.pending_memory(scope)
        self.assertEqual(cursor, 0)
        self.assertEqual(len(episodes), 2)
        processed, saved, _skipped = await self.plugin._reflect_memory(scope)
        self.assertEqual((processed, saved), (2, 1))
        self.assertEqual(len(self.records()), 1)
        self.assertFalse(self.store.opinions())
        self.assertEqual(self.store.pending_memory(scope)[0], [])

    async def test_night_impression_pass_does_not_consume_memory_progress(self):
        self.fields = {}
        self.event = Event(text="我喜欢安静的海边", mid="night-memory")
        self.event.reply("我记下了。")
        await self.plugin.after_message_sent(self.event)
        scope_row = self.store.evidence([1], identity_only=True)[0]
        scope = tuple(
            scope_row[key]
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

        result = await self.plugin.run_nightly(impressions_only=True)

        self.assertTrue(result["ok"])
        self.assertFalse(self.records())
        self.assertEqual(len(self.store.pending_memory(scope)[0]), 2)

    async def test_core_update_and_source_restoration(self):
        await self.tell("我住在成都")
        old = self.records()[0]
        self.assertIn("成都", await self.ask("你好"))
        await self.tell("我现在搬去南京了", action="revise", id=old["id"])
        now = await self.ask("我现在住哪")
        self.assertNotIn("成都", now)
        self.assertIn("南京", now)
        self.assertIn("成都", await self.ask("我以前住哪"))
        current = self.records()[0]
        self.assertEqual(current["evidence_ids"], [3])
        version = self.store.memory_history(old["id"])[0]
        self.store.change_memory(old["id"], current["updated_at"], {}, version["id"])
        self.assertNotIn("南京", await self.ask("我现在住哪"))
        self.assertEqual(self.ctx.calls, 2)
        self.assertFalse(self.store.opinions())
        self.assertEqual(len(self.store.memory_history(old["id"])), 2)

    async def test_support_is_not_a_new_version(self):
        await self.tell("我住在成都")
        await self.tell("我住在成都")
        self.assertEqual(len(self.records()), 1)
        item = self.records()[0]
        self.assertEqual(item["evidence_ids"], [1, 3])
        self.assertEqual(self.store.memory_history(item["id"]), [])
        self.store.change_memory(
            item["id"], item["updated_at"], {"status": "retracted", "reason": "误记"}
        )
        self.assertFalse(await self.ask("现在住址"))
        self.assertEqual(self.store.episode_count(), 4)

    async def test_repeated_support_can_promote_and_demote_without_erasing_evidence(
        self,
    ):
        await self.tell("我住在成都", importance=0.65)
        initial = self.records()[0]
        self.assertFalse(initial["is_core"])
        for index, (importance, confidence, selected) in enumerate(
            [(0.96, 0.97, True), (0.74, 0.9, True), (0.92, 0.55, False)], 2
        ):
            await self.tell(
                "我住在成都",
                action="revise",
                id=initial["id"],
                importance=importance,
                confidence=confidence,
            )
            row = self.records()[0]
            self.assertEqual(row["is_core"], selected)
            self.assertEqual(row["importance"], importance)
            self.assertEqual(row["core_turns"], index)
        self.assertEqual(row["evidence_ids"], [1, 3, 5, 7])
        self.assertEqual(self.store.memory_history(row["id"]), [])
        self.assertEqual(
            [x["selected"] for x in self.store.core_history(row["id"])], [0, 1]
        )

    async def test_only_topical_hits_renew_cores_and_demotion_preserves_versions(self):
        await self.tell("我住在成都")
        mid = self.records()[0]["id"]
        await self.tell("我现在搬去南京了", id=mid, action="revise")
        await self.ask("你好")
        self.assertEqual(self.store.memory(mid)["core_touched_at"], 0)
        start = time.time()
        with patch("time.time", return_value=start + 150 * 86400):
            await self.ask("南京")
        self.assertEqual(self.store.maintain_cores(now=start + 190 * 86400), 0)
        self.assertEqual(self.store.maintain_cores(now=start + 350 * 86400), 1)
        self.assertEqual(self.store.maintain_cores(now=start + 351 * 86400), 0)
        self.assertNotIn("南京", await self.ask("你好"))
        self.assertIn("南京", await self.ask("南京"))
        self.assertEqual(len(self.store.memory_history(mid)), 1)
        self.assertEqual(self.store.episode_count(), 4)
        self.assertEqual(self.store.forget_faded_memories(30)["memories"], 0)

    async def test_single_value_current_fact_uses_only_visible_branches(self):
        self.store.set_settings({"share_same_user": True, "share_raw": True})
        await self.tell("我住在成都")
        dm = Event(group="", text="我现在搬去南京了", mid="new", cid="c2")
        await self.plugin.after_message_sent(dm)
        self.assertTrue((await self.plugin.run_memories())["ok"])
        for event, query, old, new in [
            (dm, "你好", False, True),
            (self.event, "你好", False, True),
            (Event(user="bob"), "你好", True, False),
            (dm, "只查群聊里的现居地", True, False),
            (dm, "我以前住哪", True, True),
        ]:
            answer = await self.plugin.compose_context(
                query=query, session_context=event.session()
            )
            self.assertEqual(("成都" in answer, "南京" in answer), (old, new), answer)
        self.store.set_settings({"share_same_user": False})
        self.assertIn("成都", await self.ask("你好"))
        self.assertNotIn("南京", await self.ask("你好"))

    async def test_night_vote_needs_same_account_quote_and_uses_existing_call(self):
        self.store.set_settings({"impressions": True, "share_same_user": True})
        await self.tell(
            "我喜欢看星星", subject="星空", kind="preference", slot="", importance=0.75
        )
        row = self.records()[0]
        await self.plugin.after_message_sent(
            Event(mid="other", user="bob", text="我喜欢看星星")
        )

        def reply(prompt):
            data = json.loads(prompt)
            user = next(e for e in reversed(data["episodes"]) if e["role"] == "user")
            vote = {
                "id": row["id"],
                "decision": "promote",
                "evidence_ids": [user["id"]],
                "quote": user["content"],
                "reason": "我在意他一直喜欢的事",
            }
            return json.dumps(
                {
                    "updates": [],
                    "core_reviews": [
                        {**vote, "evidence_ids": [1], "quote": "没有说过的话"},
                        vote,
                    ],
                }
            )

        self.ctx.reply_factory = reply
        self.assertTrue((await self.plugin.run_nightly())["ok"])
        self.assertFalse(self.store.memory(row["id"])["is_core"])
        await self.plugin.after_message_sent(Event(mid="again", text="我喜欢看星星"))
        self.assertTrue((await self.plugin.run_nightly())["ok"])
        self.assertTrue(self.store.memory(row["id"])["is_core"])
        self.assertIn("星星", await self.ask("你好"))
        change = self.store.core_history(row["id"])[0]
        self.assertEqual(change["evidence_ids"], [5])
        self.assertIn("我在意", change["reason"])
        self.assertTrue((await self.plugin.run_nightly())["ok"])
        self.assertEqual(self.ctx.calls, 3)

    async def test_privacy_and_unsupported_assertion(self):
        for content in ("假如我住在成都", "他说他住在成都", "我住在成都吗？"):
            await self.tell(content)
        self.assertFalse(self.records())
        await self.tell("我住在天津", quote="我住在成都")
        self.assertFalse(self.records())
        await self.tell("我住在重庆")
        self.store.set_settings({"share_other": True})
        self.assertIn("重庆", await self.ask("你好", cid="c2"))
        for override in (
            {"user_id": "bob"},
            {"persona_id": "new"},
            {"bot_id": "other"},
            {"group_id": "another"},
            {"session_id": "other:group:g"},
        ):
            self.assertEqual(await self.ask("重庆", **override), "")

    async def test_expiry_and_casual_context(self):
        await self.tell("我住在成都", expires_at="2020-01-03")
        self.assertEqual(self.store.listing(filters="core")[1], 0)
        self.assertEqual(self.store.counts()["memory_core"], 0)
        self.assertNotIn("成都", await self.ask("住在成都吗"))
        self.assertIn("成都", await self.ask("以前住在成都吗"))
        await self.tell(
            "我喜欢无糖拿铁",
            kind="preference",
            slot="",
            importance=0.5,
            subject="饮品",
            tags=["咖啡", "饮料"],
        )
        self.assertIn("拿铁", await self.ask("咖啡"))
        self.assertEqual(await self.ask("晚安"), "")

    def test_calendar(self):
        today = date(2026, 1, 2)
        self.assertEqual(time_range("上周三", today), ("2025-12-24",) * 2)
        self.assertEqual(time_range("上个月", today), ("2025-12-01", "2025-12-31"))
        self.assertEqual(time_range("我最近在上月光陶艺课", today), ("", ""))
        self.assertEqual(time_range("去年", today), ("2025-01-01", "2025-12-31"))
        self.assertEqual(time_range("2026年2月30日", today), ("invalid",) * 2)

    async def test_embedding_is_opt_in_scoped_and_falls_back(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from astrbot_plugin_perspective_memory import providers

        model = SimpleNamespace(
            get_dim=lambda: 2,
            meta=lambda: SimpleNamespace(id="offline", model="v1"),
            get_embeddings=AsyncMock(return_value=[[1, 0]]),
            get_embedding=AsyncMock(return_value=[1, 0]),
        )
        self.ctx.get_all_embedding_providers = lambda: [model]
        await self.tell("我住在成都", importance=0.4)
        model.get_embeddings.assert_not_awaited()
        self.store.set_settings({"embedding_provider": "offline"})
        self.assertEqual(await providers.index(self.store, self.ctx, "offline"), 1)
        self.assertEqual(await self.ask("安家何处", user_id="bob"), "")
        model.get_embedding.assert_not_awaited()
        self.assertIn("成都", await self.ask("安家何处"))
        model.get_embedding.return_value = [float("nan"), 0]
        self.assertIn("成都", await self.ask("住在哪"))
        model.get_embedding.side_effect = TimeoutError()
        self.assertIn("成都", await self.ask("现居"))
        item = self.records()[0]
        self.store.change_memory(item["id"], item["updated_at"], {"claim": "迁往杭州"})
        self.assertEqual(self.store.counts()["indexed"], 0)

    async def test_revision_across_users_is_rejected(self):
        await self.tell("我住在成都")
        old = self.records()[0]
        event = Event(user="mallory", mid="q9", text="我住在上海")
        await self.plugin.after_message_sent(event)
        self.fields = {"action": "revise", "id": old["id"]}
        self.assertFalse((await self.plugin.run_memories())["ok"])
        self.assertEqual(self.records()[0]["claim"], "我住在成都")
        self.assertEqual(self.store.pending("香夜梨")[1], 0)
        self.assertEqual(len(self.store.ready_memory_sessions(1, 0, manual=True)), 1)

    async def test_noisy_near_match_is_not_an_answer(self):
        await self.tell(
            "我喜欢手绘地图",
            kind="preference",
            slot="",
            importance=0.4,
            tags=["绘画"],
            subject="爱好",
        )
        self.assertEqual(await self.ask("我喜欢什么型号的手机"), "")
        self.assertEqual(await self.ask("我喜欢喝什么牌子的果汁"), "")
        self.assertIn("手绘地图", await self.ask("绘画"))

    async def test_compact_batch_preserves_partner_and_audience(self):
        self.store.set_settings({"impressions": True})
        for i in range(8):
            event = Event(
                group=f"g{i % 2}",
                user="alice" if i % 2 == 0 else "bob",
                mid=f"m{i}",
                text=f"我的爱好是陶艺{i}",
            )
            await self.plugin.after_message_sent(event)

        def answer(prompt):
            data = json.loads(prompt)
            self.assertEqual(len(data["sessions"]), 2)
            self.assertEqual(len(data["episodes"]), 16)
            self.assertNotIn("alice", prompt)
            self.assertNotIn("bob", prompt)
            changes = []
            for source in [data["episodes"][0], data["episodes"][2]]:
                group = data["sessions"][source["session"]]
                e = {
                    **source,
                    "speaker_id": group["partner"],
                    "audience_key": group["audience_key"],
                }
                changes.append(
                    candidate(e, subject="陶艺", claim=e["content"], quote=e["content"])
                )
            return json.dumps({"memories": [], "updates": changes})

        self.ctx.reply_factory = answer
        self.assertTrue((await self.plugin.run_nightly())["ok"])
        self.assertEqual(self.ctx.calls, 1)
        self.assertEqual(
            {r["audience_keys"][0] for r in self.store.opinions()},
            {"group:p:b1:g0|alice", "group:p:b1:g1|bob"},
        )

    async def test_same_turn_pairing_does_not_join_other_user(self):
        question = "我们选的是哪个集合地点？"
        self.event = Event(mid="10", text=question)
        self.event.reply("月光展馆西门。")
        other = Event(mid="11", user="bob", text=question)
        other.reply("大厦中庭。")
        await self.plugin.after_message_sent(self.event)
        await self.plugin.after_message_sent(other)
        text = await self.ask("上次的集合地点")
        self.assertIn("月光展馆西门", text)
        self.assertNotIn("大厦中庭", text)
        text = await self.ask("集合地点", user_id="bob")
        self.assertIn("大厦中庭", text)
        self.assertNotIn("月光展馆西门", text)

    async def test_same_user_group_private_sharing_keeps_other_private_isolated(self):
        self.store.set_settings({"share_same_user": True, "share_raw": True})
        conversations = [
            (Event(group="", user="alice", mid="dm-a", text="我在同一幅画的私聊里说Alice私聊感受"), "Alice私聊画作感受"),
            (Event(group="g1", user="alice", mid="group-a", text="我在同一幅画的群聊里说Alice群聊感受"), "Alice群聊画作感受"),
            (Event(group="g1", user="bob", mid="group-b", text="我在同一幅画的群聊里说Bob群聊感受"), "Bob群聊画作感受"),
            (Event(group="", user="bob", mid="dm-b", text="我在同一幅画的私聊里说Bob私聊秘密"), "Bob私聊画作秘密"),
        ]
        for event, claim in conversations:
            self.fields = {
                "subject": "同一幅画",
                "claim": claim,
                "slot": "",
                "tags": ["画作", "共同主题"],
            }
            self.event = event
            event.reply("收到。")
            await self.plugin.after_message_sent(event)
            result = await self.plugin.run_memories()
            self.assertTrue(result["ok"], result)

        async def recall(event):
            self.event = event
            return await self.ask("同一幅画")

        alice_dm = await recall(Event(group="", user="alice", mid="ask-a-dm"))
        self.assertIn("Alice私聊画作感受", alice_dm)
        self.assertIn("Alice群聊画作感受", alice_dm)
        self.assertIn("原话说话者：虚构名字 · lice", alice_dm)
        self.assertNotIn("Bob私聊画作秘密", alice_dm)
        self.assertNotIn("Bob私聊秘密", alice_dm)

        group_event = Event(group="g1", user="alice", mid="ask-a-g1")
        alice_group = await recall(group_event)
        self.assertIn("Alice私聊画作感受", alice_group)
        self.assertIn("Alice群聊画作感受", alice_group)
        self.assertIn("Bob群聊画作感受", alice_group)
        self.assertIn("原话说话者：虚构名字 · bob", alice_group)
        self.assertNotIn("Bob私聊画作秘密", alice_group)
        self.assertNotIn("Bob私聊秘密", alice_group)

        alice_other_group = await recall(Event(group="g2", user="alice", mid="ask-a-g2"))
        self.assertIn("Alice私聊画作感受", alice_other_group)
        self.assertNotIn("Bob群聊画作感受", alice_other_group)

        bob_group = await recall(Event(group="g1", user="bob", mid="ask-b-g1"))
        self.assertIn("Bob私聊画作秘密", bob_group)
        self.assertIn("Alice群聊画作感受", bob_group)
        self.assertIn("原话说话者：虚构名字 · lice", bob_group)
        self.assertNotIn("Alice私聊画作感受", bob_group)
        self.assertNotIn("Alice私聊感受", bob_group)

        wrong_persona = Event(group="g1", user="alice", mid="ask-other", persona="另一个人格")
        self.assertEqual(await recall(wrong_persona), "")

    async def test_two_long_term_layers_share_slots_and_obey_audience(self):
        self.store.set_settings({"share_same_user": True, "share_raw": False})
        for n in range(6):
            user = "bob" if n == 1 else "alice"
            e = Event(
                group="" if n < 2 else "g", user=user, mid=f"s{n}", text=f"画展路线{n}"
            )
            self.fields = {
                "subject": "画展",
                "slot": "",
                "tags": ["画展"],
                "claim": f"参观方案{n}",
                "importance": 0.4 if n < 2 else 0.8,
            }
            e.reply("知道了")
            await self.plugin.after_message_sent(e)
            self.assertTrue((await self.plugin.run_memories())["ok"])

        calls = self.ctx.calls
        session = Event().session()
        result = await self.plugin.search("画展", session, 2, 1100)
        memories = [m for m in result["results"] if m["kind"] != "raw"]
        self.assertEqual(len(memories), 2)
        self.assertEqual({m["layer"] for m in memories}, {"private", "group"})
        self.assertIn("参观方案0", result["context"])
        self.assertNotIn("参观方案1", result["context"])
        self.assertNotIn("画展路线0", result["context"])
        self.assertIn("私聊记忆", result["context"])
        self.assertIn("群聊记忆", result["context"])
        self.assertIn("1 条", result["paths"]["private"])
        self.assertIn("1 条", result["paths"]["group"])
        self.assertLessEqual(len(result["context"]), 1100)
        req = SimpleNamespace(system_prompt="")
        with patch.object(
            self.store,
            "recent",
            side_effect=AssertionError("duplicate transcript search"),
        ):
            await self.plugin.on_llm_request(Event(text="画展", mid="auto"), req)
        logged = self.plugin._injection_log[0]
        self.assertIn("私聊记忆", req.system_prompt)
        self.assertIn("群聊记忆", req.system_prompt)
        self.assertFalse(any(r["kind"] == "raw" for r in logged["results"]))
        self.assertNotIn("参观方案1", req.system_prompt)
        for question, layer in (
            ("只查私聊里的画展", "private"),
            ("群里的画展", "group"),
        ):
            result = await self.plugin.search(question, session, 2, 1100)
            self.assertEqual(
                {m["layer"] for m in result["results"] if m["kind"] != "raw"}, {layer}
            )
            if layer == "private":
                self.assertNotIn("画展路线", result["context"])
            else:
                self.assertNotIn("参观方案0", result["context"])
        self.store.set_settings({"share_same_user": False})
        result = await self.plugin.search("画展", session, 2, 1100)
        self.assertNotIn("参观方案0", result["context"])
        self.assertNotIn("private", result["paths"])
        self.assertEqual(self.ctx.calls, calls)

    async def test_recent_layers_use_observation_time_and_never_revive_or_leak(self):
        self.store.set_settings({"share_same_user": True, "share_raw": False})
        for n, (group, user, claim) in enumerate(
            (
                ("", "alice", "旧私聊方案"),
                ("g", "alice", "展馆走北门"),
                ("", "alice", "海报用暖杏色"),
                ("g", "bob", "别人的行程"),
                ("", "bob", "不能出现的私聊"),
                ("other", "alice", "另一群安排"),
            )
        ):
            e = Event(group=group, user=user, mid=f"r{n}", text=f"来源凭据{n}")
            self.fields = {
                "subject": f"活动{n}",
                "slot": "",
                "tags": [],
                "claim": claim,
                "importance": 0.4,
            }
            e.reply("收到")
            await self.plugin.after_message_sent(e)
            self.assertTrue((await self.plugin.run_memories())["ok"])
        self.plugin._recent.rooms.clear()
        calls = self.ctx.calls
        req = SimpleNamespace(system_prompt="")
        await self.plugin.on_llm_request(
            Event(text="就按之前商量的办吧", mid="go"), req
        )
        log = self.plugin._injection_log[0]
        for label, phrase in (
            ("最近私聊记忆", "海报用暖杏色"),
            ("最近群聊记忆", "展馆走北门"),
        ):
            self.assertIn(label, req.system_prompt)
            self.assertIn(label, " ".join(log["paths"].values()))
            self.assertEqual(req.system_prompt.count(phrase), 1)
        for phrase in (
            "旧私聊方案",
            "别人的行程",
            "不能出现的私聊",
            "另一群安排",
            "来源凭据",
        ):
            self.assertNotIn(phrase, req.system_prompt)
        self.assertEqual(
            self.store.db.execute("SELECT sum(access_count) FROM memories").fetchone()[
                0
            ],
            0,
        )
        self.assertEqual(self.ctx.calls, calls)
        with self.store.db:
            self.store.db.execute("UPDATE memories SET observed_at=observed_at-90000")
        req = SimpleNamespace(system_prompt="")
        await self.plugin.on_llm_request(Event(text="照原计划推进", mid="old"), req)
        self.assertNotIn("海报用暖杏色", req.system_prompt)
        self.assertNotIn("展馆走北门", req.system_prompt)

    async def test_live_handoff_replaces_its_own_recent_background_not_topic_hits(self):
        self.store.set_settings({"share_same_user": True, "share_raw": True})
        await self.tell(
            "封面备选是海蓝和烟灰",
            subject="配色备选",
            slot="",
            importance=0.5,
            tags=["美术"],
        )
        req = SimpleNamespace(system_prompt="")
        await self.plugin.on_llm_request(
            Event(group="", cid="dm", text="就定后面那个", mid="pick"), req
        )
        self.assertEqual(req.system_prompt.count("封面备选是海蓝和烟灰"), 1)
        log = self.plugin._injection_log[0]
        self.assertIn("即时上下文覆盖", log["paths"]["latest_group"])
        self.assertIn("跨会话接续", log["paths"]["recent"])
        result = await self.plugin.search("配色备选", self.event.session(), 6, 800)
        self.assertIn("已在相关记忆中", result["paths"]["latest_group"])
        self.assertLessEqual(result["chars"], 800)
        self.assertFalse(any(row.get("recent_only") for row in result["results"]))
        for text in (
            "换个话题",
            "晚安",
            "昨天的画",
            "我在群里说了什么",
            "只看私聊记录",
        ):
            result = await self.plugin.search(text, self.event.session(), 6, 800)
            self.assertNotIn("latest_group", result["paths"], text)

    async def test_same_user_mode_never_uses_portable_view_to_bypass_private_boundary(self):
        self.store.set_settings(
            {"impressions": True, "share_self": True, "share_same_user": True}
        )
        cases = [
            (Event(group="", user="alice", mid="view-dm-a"), "留白值得慢慢看"),
            (Event(group="g1", user="alice", mid="view-group-a"), "留白要留出气息"),
            (Event(group="g1", user="bob", mid="view-group-b"), "墨色压低后更有重量"),
            (Event(group="", user="bob", mid="view-dm-b"), "雾色适合反复观察"),
        ]
        for event, claim in cases:
            before = self.store.episode_count()
            await self.plugin.after_message_sent(event)
            assistant = next(
                row
                for row in self.store.episodes(limit=20)
                if row["id"] > before and row["role"] == "assistant"
            )
            audience = assistant["audience_key"]
            self.store.commit_batch(
                "香夜梨",
                assistant["id"],
                [
                    {
                        "action": "create",
                        "id": None,
                        "kind": "self_view",
                        "subject": "水墨画",
                        "claim": claim,
                        "evidence_mode": "direct",
                        "confidence": 0.9,
                        "is_core": False,
                        "evidence_ids": [assistant["id"]],
                        "audience_keys": [audience],
                        "reason": "自我直接表达",
                    }
                ],
            )

        async def recall(event):
            self.event = event
            return await self.ask("水墨画")

        alice_dm = await recall(Event(group="", user="alice", mid="ask-a"))
        self.assertIn("留白值得慢慢看", alice_dm)
        self.assertIn("留白要留出气息", alice_dm)
        self.assertNotIn("雾色适合反复观察", alice_dm)

        bob_group = await recall(Event(group="g1", user="bob", mid="ask-b"))
        self.assertIn("墨色压低后更有重量", bob_group)
        self.assertIn("留白要留出气息", bob_group)
        self.assertNotIn("留白值得慢慢看", bob_group)

    async def test_manual_correction_and_pin_do_not_revive_raw(self):
        await self.tell("我住在台北")
        item = self.records()[0]
        edited = self.store.change_memory(
            item["id"], item["updated_at"], {"claim": "现居高雄"}
        )
        self.store.change_memory(
            item["id"], edited["updated_at"], {"core_policy": "pinned"}
        )
        context = await self.ask("我现在住在哪")
        self.assertIn("高雄", context)
        self.assertNotIn("台北", context)
        self.assertIn("台北", await self.ask("我以前住哪"))

    async def test_echo_view_does_not_block_memory(self):
        self.store.set_settings({"impressions": True})

        def echo(prompt):
            user = json.loads(prompt)["episodes"][0]
            return json.dumps(
                {
                    "memories": [record(user)],
                    "updates": [
                        candidate(
                            user,
                            own=True,
                            subject="城市",
                            claim=user["content"],
                            quote=user["content"],
                            evidence_mode="self_reflection",
                        )
                    ],
                }
            )

        self.ctx.reply_factory = echo
        await self.tell("我住在成都")
        self.assertEqual(len(self.records()), 1)
        self.assertFalse(self.store.opinions())
        self.assertTrue((await self.plugin.run_nightly())["ok"])
        self.assertFalse(self.store.opinions())
        self.assertIn("跳过 1", self.store.run_status()[0]["last_status"])
