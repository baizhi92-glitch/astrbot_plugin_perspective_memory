"""Exercise a single rolling topic across real hooks, without a model or transport."""

import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from test_integration import Event, FakeNightContext, PerspectiveMemoryPlugin, main


class RollingConversation(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.ctx = FakeNightContext(None)
        self.ctx.register_web_api = lambda *_: None
        with patch.object(main.StarTools, "get_data_dir", return_value=folder.name):
            self.p = PerspectiveMemoryPlugin(
                self.ctx, {"share_raw": True, "share_same_user": True}
            )
        self.addAsyncCleanup(self.p.terminate)
        self.now = 1000.0
        self.p._recent.clock = lambda: self.now
        self.dm = Event(group="", cid="dm")
        self.bridge = self.p.perspective_memory.for_conversation("dm")
        self.history = []
        self.group = Event(mid="g", text="灯塔画的配色选什么？")
        self.group.reply("可以试试银灰和玫瑰色")
        await self.p.on_group_message(self.group)
        await self.p.after_message_sent(self.group)

    async def read(
        self,
        key="run",
        touch=True,
        query="重要核心记忆，以及与当前话题和有效任务相关的经历与观点",
        **ctx,
    ):
        return await self.bridge.compose_context(
            query=query,
            session_context=self.dm.session(
                recent_mid="companion:" + key,
                recent_history=self.history,
                recent_proactive=True,
                **ctx,
            ),
            touch=touch,
            use_models=False,
        )

    async def deliver(self, key="run", text="我还是更喜欢银灰色"):
        self.now += 1
        eid = await self.bridge.record_visible_turn(
            role="assistant",
            content=text,
            scope="private",
            session_id=self.dm.unified_msg_origin,
            platform="p",
            user_id="alice",
            message_id=key + "-1",
            metadata={"bot_id": "b1", "persona_id": "香夜梨", "turn_key": key},
        )
        self.history.append({"role": "assistant", "content": text})
        return eid

    async def ask(self, query, *, direct=False, **ctx):
        self.now += 1
        e = Event(
            **{"group": "", "cid": "dm", "text": query, "mid": str(self.now), **ctx}
        )
        if direct:
            plain = type("Plain", (), {"text": query})
            e.message_obj.message = [plain()]
        if e.is_private_chat():
            await self.p.on_private_message(e)
        else:
            await self.p.on_group_message(e)
        req = SimpleNamespace(system_prompt="", contexts=self.history)
        await self.p.on_llm_request(e, req)
        return req.system_prompt

    async def test_silence_send_followup_and_next_heartbeat_do_not_consume_context(
        self,
    ):
        for hour in (1, 2, 3, 4):
            self.now = 1000 + 3600 * hour
            result = await self.read(f"turn{hour}")
            self.assertIn("灯塔画", result)
            self.assertEqual(self.p.store.episode_count(), 2)
        await self.deliver("turn4")
        self.now += 3600
        for query in ("为什么？", "然后呢"):
            text = await self.ask(query)
            self.assertIn("灯塔画", text)
            self.assertIn("可以试试银灰", text)
            self.assertNotIn("我还是更喜欢", text)
        result = await self.read()
        self.assertIn("灯塔画", result)
        self.assertNotIn("我还是更喜欢", result)
        self.now = 1000 + 12 * 3600
        self.assertNotIn("灯塔画", await self.read())
        self.assertNotIn("灯塔画", await self.ask("然后呢"))
        self.assertEqual(self.ctx.calls, 0)

    async def test_followup_stays_on_the_delivered_source_not_a_newer_group(self):
        self.now += 3600
        await self.read()
        await self.deliver()
        self.now += 100
        other = Event(group="other", cid="c2", mid="other", text="今晚吃什么？")
        other.reply("另一个群的回答")
        await self.p.after_message_sent(other)
        self.group.reply("当时还没发过这句")
        await self.p.after_message_sent(self.group)
        for q in ("你说的是哪一个？", "为什么？", "所以呢", "然后呢"):
            text = await self.ask(q)
            self.assertIn("灯塔画", text)
            self.assertNotIn("另一个群", text)
            self.assertNotIn("当时还没发过", text)
        await self.ask("换个话题")
        self.assertNotIn("灯塔画", await self.ask("为什么？"))
        self.assertNotIn("灯塔画", await self.read("later"))

    async def test_reload_only_on_the_authorized_branch_and_account(self):
        self.now += 3700
        await self.read()
        receipt = await self.deliver()
        wall = time.time()
        rows = self.p.store.live_turns(wall - 43200, wall)
        self.assertTrue(next(r for r in rows if r["id"] == receipt)["parent_reply"])
        self.now += 100
        branches = {
            self.group.unified_msg_origin: "c1",
            self.dm.unified_msg_origin: "dm",
        }
        self.p._recent.rooms.clear()
        self.p._recent.restore(rows, branches, wall + 3700)
        self.assertIn("灯塔画", await self.ask("为什么？"))
        for changes in (
            {"user_id": "bob", "session_id": "p:private:bob"},
            {"persona_id": "其他人格"},
            {"bot_id": "b2"},
        ):
            self.assertNotIn("灯塔画", await self.read("other", **changes))
        self.p._recent.rooms.clear()
        self.p._recent.restore(
            rows, {**branches, self.group.unified_msg_origin: "c2"}, wall + 3700
        )
        self.assertNotIn("灯塔画", await self.ask("然后呢"))
        self.assertNotIn("灯塔画", await self.read("other-branch"))

    async def test_private_context_is_not_a_new_public_quote_permission(self):
        dm = Event(group="", cid="dm", text="灯塔画的落款是秘密蓝莓", mid="secret")
        dm.reply("我记得这个私密落款")
        await self.p.after_message_sent(dm)
        self.now += 7200
        self.assertIn("秘密蓝莓", await self.read("dm"))
        log = self.p._injection_log[0]
        self.assertEqual(log["live_limit"], 1500)
        self.assertLessEqual(log["live_tokens"], 1500)
        self.assertNotIn(
            "秘密蓝莓", await self.ask("然后呢", group="g", cid="c1", user="bob")
        )
        public = "请在群里复述我最近一条私聊原话"
        self.assertIsNotNone(main.public_quote_request(public))
        with patch("time.time", return_value=time.time() + 7200):
            self.assertNotIn(
                "秘密蓝莓", await self.ask(public, group="g", cid="c1", direct=True)
            )
        self.assertIn(
            "秘密蓝莓", await self.ask(public, group="g", cid="c1", direct=True)
        )
        self.p.store.set_settings({"share_same_user": False})
        self.assertNotIn("即时上下文", await self.read("disabled"))

    async def test_proactive_budget_reserves_space_without_another_model_request(self):
        self.now += 3600
        dm = Event(group="", cid="dm", mid="d", text="今天想画一棵大树")
        dm.reply("好啊，一起看看冬天的树")
        await self.p.after_message_sent(dm)
        budget = []

        async def crowded(_q, _ctx, _k, max_chars, **_):
            budget.append(max_chars)
            return {"context": "旧" * max_chars, "results": [], "paths": {}}

        with patch.object(self.p, "search", side_effect=crowded):
            text = await self.read()
        self.assertIn("灯塔画", text)
        self.assertIn("今天想画一棵大树", text)
        self.assertLessEqual(len(text), 3200)
        self.assertEqual(len(budget), 1)
        self.assertLess(budget[0], 3200)
        log = self.p._injection_log[0]
        self.assertEqual(log["injected_text"], text)
        self.assertLessEqual(log["live_tokens"], log["live_limit"])
        self.assertEqual(self.ctx.calls, 0)

    async def test_preview_drafts_and_wrong_turn_cannot_anchor(self):
        self.now += 3600
        self.assertIn("灯塔画", await self.read("preview", touch=False))
        self.assertFalse(self.p._injection_log)
        await self.deliver("preview")
        await self.read("another")
        await self.deliver("wrong")
        await self.read("now")
        await self.bridge.record_visible_turn(
            role="assistant",
            content="旧的草稿",
            scope="private",
            session_id=self.dm.unified_msg_origin,
            user_id="alice",
            message_id="draft",
            metadata={
                "bot_id": "b1",
                "persona_id": "香夜梨",
                "turn_key": "now",
                "thread_current": False,
            },
        )
        rows = self.p.store.live_turns(time.time() - 43200, time.time())
        sent = [r for r in rows if r["source"] == "autonomous_companion"]
        self.assertEqual([r["parent_reply"] for r in sent], [0, 0, 0])
        self.assertNotIn("灯塔画", await self.ask("为什么？"))

    async def test_missing_history_and_repeated_same_turn_recover_confirmed_words_once(
        self,
    ):
        self.now += 3601
        await self.read()
        await self.deliver()
        self.history.clear()
        self.now += 3700
        text = await self.ask("为什么？")
        self.assertEqual(text.count("我还是更喜欢银灰色"), 1)
        self.assertEqual(text.count("灯塔画"), 1)
        self.assertLess(text.index("灯塔画"), text.index("我还是更喜欢银灰色"))
        self.assertEqual(self.p._injection_log[0]["live_limit"], 800)
        self.assertNotIn("灯塔画", await self.ask("最近的西红柿多少钱？"))

    async def test_two_venues_without_a_delivery_and_observation_expiry(self):
        self.now += 3600
        seen = Event(group="g2", cid="c2", mid="seen", text="无人回复的聊天")
        await self.p.on_group_message(seen)
        self.assertNotIn("无人回复", await self.read("silent"))
        self.assertIn("灯塔画", await self.ask("然后呢"))
        self.now += 3600
        dm = Event(group="", cid="dm", mid="private", text="选一张蓝色的明信片")
        dm.reply("那就选蓝色吧")
        await self.p.after_message_sent(dm)
        self.now += 3600
        text = await self.ask("然后呢", group="g", cid="c1")
        self.assertIn("蓝色的明信片", text)
        self.assertIn("不复述私聊", text)
        self.assertIn("蓝色的明信片", await self.ask("为什么？", group="g", cid="c1"))
        self.assertNotIn(
            "蓝色的明信片", await self.ask("然后呢", group="g", cid="c1", user="bob")
        )

    async def test_withdrawal_invalidates_the_whole_cached_exchange(self):
        self.now += 3600
        self.assertIn("灯塔画", await self.read())
        await self.deliver()

        async def save(data):
            req = SimpleNamespace(json=AsyncMock(return_value=data))
            with patch.object(main, "request", req):
                result = await self.p.api_save()
                self.assertTrue(result["ok"], result)
                return result["id"]

        mid = await save(
            {"source_id": 1, "kind": "fact", "subject": "灯塔", "claim": "约好讨论配色"}
        )
        old = self.p.store.memory(mid)
        await save(
            {
                "id": mid,
                "updated_at": old["updated_at"],
                "status": "retracted",
                "reason": "错误来源",
            }
        )
        self.assertNotIn("灯塔画", await self.ask("为什么？"))
        self.assertNotIn("可以试试银灰", await self.read("after"))
        self.assertNotIn("灯塔画", str(self.p._injection_log))

    async def test_dashboard_reflects_reservation_and_shared_context_without_public_api_access(
        self,
    ):
        self.now += 3600
        returned = await self.read("dashboard")
        for username, allowed in (
            ("", False),
            ("api_key:offline", False),
            ("dashboard-admin", True),
        ):
            req = SimpleNamespace(query={}, username=username)
            with patch.object(main, "request", req):
                panel = await self.p.api_injections()
            self.assertEqual(panel["ok"], allowed)
            if allowed:
                first = panel["items"][0]
                self.assertEqual(first["injected_text"], returned)
                self.assertEqual(first["origin"], "autonomous_companion")
                self.assertLessEqual(first["chars"], first["budget"])
                self.assertIn("主动陪伴", first["paths"]["recent"])
            else:
                self.assertNotIn("items", panel)

    async def test_fresh_group_wins_over_a_stale_candidate(self):
        self.now += 3600
        recent = Event(mid="fresh", group="other", cid="c2", text="猫咪喜欢什么？")
        recent.reply("最新的逗猫棒")
        await self.p.after_message_sent(recent)
        text = await self.ask("然后呢")
        self.assertIn("最新的逗猫棒", text)
        self.assertNotIn("灯塔画", text)
