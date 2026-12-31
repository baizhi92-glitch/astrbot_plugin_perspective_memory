"""End-to-end simulations. No live AstrBot, platform, or paid provider."""

import json
import tempfile
import time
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
from astrbot_plugin_perspective_memory.retrieval import speech_query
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


class Plain:
    def __init__(self, text):
        self.text = text


class At:
    def __init__(self, qq):
        self.qq = qq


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
        req = SimpleNamespace(
            json=AsyncMock(return_value=data), query=query or {}, username="dashboard"
        )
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

    async def test_switch_preserves_burst_when_long_term_knows_the_last_pair(self):
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        tick = [500.0]
        self.plugin._recent.clock = lambda: tick[0]
        for i, fragment in enumerate(("新版支持", "切到私聊也能继续", "聊刚才的内容")):
            await self.plugin.on_group_message(Event(mid=f"bg{i}", text=fragment))
            tick[0] += 6
        q = "知道我在说什么吗"
        turn = Event(mid="ask", text=q)
        await self.plugin.on_group_message(turn)
        tick[0] += 10
        answer = "你是在测试连续对话。"
        turn.reply(answer)
        await self.plugin.after_message_sent(turn)
        tick[0] += 18
        dm = Event(group="", cid="dm", mid="repeat", text=q)
        await self.plugin.on_private_message(dm)
        baseline = await self.plugin.search(q, self.plugin._session(dm), 6, 3200)
        self.assertIn(q, baseline["context"])
        self.assertIn(answer, baseline["context"])
        req = SimpleNamespace(
            system_prompt="基础人格", contexts=[{"role": "user", "content": "昨天的旧任务"}]
        )
        await self.plugin.on_llm_request(dm, req)
        entry = self.plugin._injection_log[0]
        self.assertIn("跨会话接续", entry["paths"]["recent"])
        self.assertEqual(req.system_prompt, "基础人格" + entry["injected_text"])
        self.assertEqual(req.system_prompt.count(q), 1)
        self.assertEqual(req.system_prompt.count(answer), 1)
        self.assertIn("新版支持", req.system_prompt)
        self.assertIn("切到私聊也能继续", req.system_prompt)
        self.assertLessEqual(entry["live_tokens"], 800)
        self.assertEqual(self.store.episode_count(), 3)
        self.assertEqual(self.ctx.calls, 0)

    async def test_my_group_words_use_only_the_senders_recent_quote(self):
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        turn = Event(mid="call", text="咕咕嘎嘎")
        turn.reply("我的回答不是他的原话")
        await self.plugin.after_message_sent(turn)
        await self.plugin.on_group_message(Event(mid="b", user="bob", text="旁人发言"))
        dm = Event(group="", cid="dm", mid="ask", text="我在群里说啥")
        tools = object()
        req = SimpleNamespace(system_prompt="人格", func_tool=tools)
        await self.plugin.on_llm_request(dm, req)
        self.assertIn("咕咕嘎嘎", req.system_prompt)
        self.assertNotIn("我的回答", req.system_prompt)
        self.assertNotIn("旁人发言", req.system_prompt)
        self.assertNotIn("我在群里说啥", req.system_prompt)
        self.assertIs(req.func_tool, tools)
        self.assertIn("直接依据", req.system_prompt)
        self.assertIn("本人原话", self.plugin._injection_log[0]["paths"]["recent"])
        other = Event(mid="other", text="查一下群公告，再告诉我昨天说了什么")
        normal = SimpleNamespace(system_prompt="", func_tool=tools)
        await self.plugin.on_llm_request(other, normal)
        self.assertIs(normal.func_tool, tools)
        self.assertEqual(self.ctx.calls, 0)

    async def test_group_question_survives_later_reactions_and_a_new_followup(self):
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        now = [1000.0]
        self.plugin._recent.clock = lambda: now[0]
        question = Event(mid="ask", text="私聊记忆")
        await self.plugin.on_group_message(question)
        now[0] += 12
        question.reply("我有一些你之前说过的话。")
        await self.plugin.after_message_sent(question)
        now[0] += 14
        await self.plugin.on_group_message(Event(mid="emoji", text="👌🏿"))
        await self.plugin.on_group_message(
            Event(mid="other", user="bob", text="旁人的原话")
        )
        now[0] += 2
        await self.plugin.on_group_message(Event(mid="ack", text="有了"))
        now[0] += 15
        tools = object()
        for i, query in enumerate(("群里我问了什么", "比如呢")):
            dm = Event(group="", cid="dm", mid=f"dm{i}", text=query)
            req = SimpleNamespace(system_prompt="", func_tool=tools)
            await self.plugin.on_llm_request(dm, req)
            log = self.plugin._injection_log[0]
            fields = [r["fields"] for r in log["results"]]
            self.assertEqual(
                [f[3] for f in fields],
                [question.text, "我有一些你之前说过的话。", "👌🏿", "有了"],
            )
            self.assertEqual(
                [f[2] for f in fields], ["当前用户", "机器人", "当前用户", "当前用户"]
            )
            self.assertTrue(
                all(f[0] == "群聊" and f[1].endswith("秒前") for f in fields)
            )
            self.assertEqual(req.system_prompt.count(question.text), 1)
            self.assertNotIn(query, req.system_prompt)
            self.assertNotIn("旁人的原话", req.system_prompt)
            self.assertNotIn("之后的新话题", req.system_prompt)
            self.assertLessEqual(log["live_tokens"], 800)
            self.assertIs(req.func_tool, tools)
            if not i:
                await self.plugin.after_message_sent(dm)
                now[0] += 20
                await self.plugin.on_group_message(
                    Event(mid="later", text="之后的新话题")
                )
        self.assertEqual(self.ctx.calls, 0)

    async def test_conversation_includes_both_voices_and_restores_older_statements(
        self,
    ):
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        scene = Event(mid="sky", text="今晚云很低")
        scene.reply("像是要下雨了")
        await self.plugin.after_message_sent(scene)
        for i, query in enumerate(("我们刚才在群里聊了什么", "比如呢")):
            req = SimpleNamespace(system_prompt="")
            await self.plugin.on_llm_request(
                Event(group="", cid="dm", mid=f"dm{i}", text=query), req
            )
            self.assertIn("今晚云很低", req.system_prompt)
            self.assertIn("像是要下雨了", req.system_prompt)
            self.assertEqual(
                [row["fields"][2] for row in self.plugin._injection_log[0]["results"]],
                ["当前用户", "机器人"],
            )
        for i in range(21):
            await self.plugin.after_message_sent(Event(mid=f"x{i}", text=f"调色{i}"))
        with self.store.db:
            self.store.db.execute("UPDATE episodes SET created_at=created_at-900")
        self.plugin._recent.rooms.clear()
        req = SimpleNamespace(system_prompt="")
        await self.plugin.on_llm_request(
            Event(group="", cid="dm", mid="dm2", text="我刚才在群里说了啥"), req
        )
        self.assertIn("调色14", req.system_prompt)
        self.assertIn("调色20", req.system_prompt)
        self.assertLessEqual(main.estimate_tokens(req.system_prompt), 800)
        await self.plugin.on_group_message(Event(mid="last", text="收工"))
        req = SimpleNamespace(system_prompt="")
        await self.plugin.on_llm_request(
            Event(group="", cid="dm", mid="dm3", text="我刚才在群里说了啥"), req
        )
        self.assertIn("今晚云很低", req.system_prompt)
        self.assertIn("收工", req.system_prompt)
        self.assertEqual(self.ctx.calls, 0)

    async def test_group_provenance_survives_a_denial_repetition_and_corrections(self):
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        now = [2000.0]
        self.plugin._recent.clock = lambda: now[0]
        older = Event(mid="old", text="那天画的草稿")
        await self.plugin.after_message_sent(older)
        now[0] += 1640
        group = Event(mid="group", text="雾散了，我拍到了山顶")
        await self.plugin.on_group_message(group)
        now[0] += 9
        answer = "我看到山顶还有积雪"
        group.reply(answer)
        await self.plugin.after_message_sent(group)
        now[0] += 31
        denial = "我看不到群聊记录"
        repeated = f"你说「{group.text}」，我说「{answer}」"
        history = [{"role": "assistant", "content": denial}]
        for i, (offset, query, response) in enumerate(
            (
                (0, "群里说了什么", denial),
                (24, "你明明知道", repeated),
                (57, "为什么要一直这样说", "是我编的"),
                (85, "那你明明知道群里有这句话", "你引用的"),
                (99, "我没引用啊", "是我记错了吗"),
                (106, "你真笨", "抱歉"),
                (125, "自己看", "我说不清来源"),
                (150, "不是编的", "我明白了"),
            )
        ):
            now[0] = 3680.0 + offset
            event = Event(group="", cid="dm", mid=f"dm{i}", text=query)
            req = SimpleNamespace(system_prompt="人格", contexts=history)
            await self.plugin.on_llm_request(event, req)
            if i != 5:
                log = self.plugin._injection_log[0]
                self.assertIn("群聊", log["paths"]["source"])
                self.assertIn("来源", req.system_prompt)
                self.assertEqual(req.system_prompt.count(group.text), 1, query)
                self.assertIn(answer, req.system_prompt, query)
                self.assertNotIn("另一个人", req.system_prompt)
                self.assertNotIn("另一段新对话", req.system_prompt)
                self.assertLessEqual(log["live_tokens"], 800)
                if offset >= 120:
                    self.assertNotIn(older.text, req.system_prompt)
            history.extend(
                [
                    {"role": "user", "content": query},
                    {"role": "assistant", "content": response},
                ]
            )
            event.reply(response)
            await self.plugin.after_message_sent(event)
            if i == 1:
                await self.plugin.after_message_sent(
                    Event(mid="later", text="另一段新对话")
                )
                await self.plugin.after_message_sent(
                    Event(mid="other", user="bob", text="另一个人")
                )
        self.assertEqual(self.ctx.calls, 0)

    async def test_saved_question_can_fill_a_gap_in_the_observation_cache(self):
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        await self.plugin.after_message_sent(
            Event(mid="first", text="海报用什么底色？")
        )
        await self.plugin.after_message_sent(
            Event(mid="unrelated", group="g2", text="另一个群的发言")
        )
        self.plugin._recent.rooms.clear()
        await self.plugin.on_group_message(Event(mid="reply", text="好的"))
        req = SimpleNamespace(system_prompt="")
        dm = Event(group="", cid="dm", mid="dm", text="群里我问了什么")
        await self.plugin.on_llm_request(dm, req)
        self.assertIn("海报用什么底色？", req.system_prompt)
        self.assertIn("好的", req.system_prompt)
        self.assertNotIn("另一个群的发言", req.system_prompt)

    async def test_reload_recovers_the_original_group_question_without_rewriting_it(
        self,
    ):
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        src = Event(mid="question", text="看看内存和显存都用在什么地方了")
        src.reply("请查看任务管理器")
        await self.plugin.after_message_sent(src)
        await self.plugin.after_message_sent(
            Event(mid="other", user="bob", text="旁人提问")
        )
        await self.plugin.after_message_sent(Event(mid="old", cid="old", text="旧分支"))
        await self.plugin.on_group_message(Event(mid="passive", text="旁观消息"))
        await self.plugin.terminate()
        with patch.object(main.StarTools, "get_data_dir", return_value=self.temp.name):
            self.plugin = PerspectiveMemoryPlugin(self.ctx)
        self.store = self.plugin.store
        await self.plugin.initialize()
        self.assertEqual(self.store.episode_count(), 6)
        tools = object()
        req = SimpleNamespace(system_prompt="人格", func_tool=tools)
        dm = Event(group="", cid="dm", mid="ask", text="群聊问了你什么")
        await self.plugin.on_llm_request(dm, req)
        self.assertIn("本人原话", self.plugin._injection_log[0]["paths"]["recent"])
        self.assertEqual(req.system_prompt.count(src.text), 1)
        for other in (dm.text, "旁人提问", "旧分支", "旁观消息", "任务管理器"):
            self.assertNotIn(other, req.system_prompt)
        self.assertIs(req.func_tool, tools)
        self.assertEqual(self.ctx.calls, 0)
        self.assertEqual(self.store.episode_count(), 7)

    async def test_uncued_context_draws_from_both_channels_and_skips_history(self):
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        for i, (g, uid, text) in enumerate(
            (
                ("", "alice", "我们订的是周五的车票"),
                ("g", "alice", "碰头地点是东门"),
                ("", "bob", "他人的车票"),
            )
        ):
            e = Event(group=g, user=uid, mid=f"pair{i}", text=text)
            e.reply(f"收到安排{i}")
            await self.plugin.after_message_sent(e)
        for g in ("", "g"):
            req = SimpleNamespace(system_prompt="人格")
            await self.plugin.on_llm_request(
                Event(group=g, mid=f"ask{g}", text="还需要补充哪些细节吗？"), req
            )
            self.assertIn("东门", req.system_prompt)
            self.assertIn("周五", req.system_prompt)
            self.assertNotIn("他人的车票", req.system_prompt)
            self.assertLessEqual(self.plugin._injection_log[0]["live_tokens"], 800)
        req = SimpleNamespace(
            system_prompt="",
            contexts=[
                {"role": "user", "content": "碰头地点是东门"},
                {"role": "assistant", "content": "收到安排1"},
            ],
        )
        await self.plugin.on_llm_request(
            Event(mid="more", text="需要准备哪些东西？"), req
        )
        self.assertNotIn("东门", req.system_prompt)
        self.assertIn("周五", req.system_prompt)
        self.assertEqual(self.ctx.calls, 0)

    async def test_restored_turns_obey_lifetime_scope_and_disable_boundary(self):
        settings = {**main.DEFAULTS, "share_raw": True, "share_same_user": True}
        self.store.set_settings(settings)
        await self.plugin.after_message_sent(Event(group="", text="仅本人可见"))
        self.store.db.execute("UPDATE episodes SET created_at=created_at-1790")
        self.plugin._recent.rooms.clear()
        tick = [5000.0]
        self.plugin._recent.clock = lambda: tick[0]
        await self.plugin.initialize()
        for ctx in (Event(user="bob"), Event(persona="另一人格")):
            self.assertFalse(self.plugin._recent.select(ctx.session(), "继续").text)
        self.assertIn(
            "仅本人可见", self.plugin._recent.select(self.e.session(), "继续").text
        )
        tick[0] += 11
        self.plugin._recent.prune()
        self.assertIn(
            "仅本人可见", self.plugin._recent.select(self.e.session(), "继续").text
        )
        tick[0] += 12 * 3600 - 1801
        self.plugin._recent.prune()
        self.assertFalse(self.plugin._recent.rooms)
        await self.plugin.after_message_sent(Event(mid="fresh", text="开关前的对话"))
        self.assertTrue(
            (await self.call("settings", {**settings, "share_raw": False}))["ok"]
        )
        self.assertTrue((await self.call("settings", settings))["ok"])
        self.assertFalse(
            self.store.live_turns(self.store.get_setting("_live_since", 0), time.time())
        )

    async def test_my_words_cover_the_day_without_foreign_speech_or_anchor_drift(self):
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        yesterday = time.time() - 86400
        for n in range(58):
            turn = Event(group="", mid=f"u{n}", text=f"画作第{n}幅")
            await self.plugin.on_private_message(turn)
        for i, (group, user, text) in enumerate(
            (
                ("", "bob", "别人的私聊"),
                ("g", "bob", "别人的群聊"),
                ("g", "alice", "我在本群说的"),
                ("g2", "alice", "我在别群说的"),
            )
        ):
            turn = Event(group=group, user=user, mid=f"e{i}", text=text)
            turn.reply("这是机器人说的")
            await self.plugin.after_message_sent(turn)
        with self.store.db:
            self.store.db.execute("UPDATE episodes SET created_at=?", (yesterday,))
        for question in ("私聊昨天我说了什么，总结一下", "那我昨天私聊说了什么"):
            result = await self.plugin.search(question, self.e.session(), 6, 3200)
            self.assertEqual(result["counts"]["raw"], 58)
            self.assertIn("画作第0幅", result["context"])
            self.assertIn("画作第57幅", result["context"])
            self.assertLessEqual(len(result["context"]), 3200)
            self.assertTrue(
                all(row["fields"][3].startswith("画作") for row in result["results"])
            )
            self.assertIn("不公开", result["context"])
        first = Event(mid="who", text="昨天我说了什么")
        await self.plugin.after_message_sent(first)
        self.assertIn("我在本群说的", await self.recall(first.text))
        self.assertNotIn("别人的", await self.recall(first.text))
        self.assertIn("画作第0幅", await self.recall("私聊呢"))
        self.assertNotIn("画作", await self.recall("私聊呢", user_id="bob"))
        self.assertNotIn("画作", await self.recall("私聊呢", cid="new"))
        self.assertNotIn("画作", await self.recall("私聊呢", persona_id="other"))
        self.assertNotIn("画作", await self.recall("私聊呢", bot_id="b2"))
        await self.plugin.after_message_sent(Event(mid="switch", text="换个话题吧"))
        self.assertNotIn("画作", await self.recall("私聊呢"))
        self.store.set_settings({"share_same_user": False})
        self.assertNotIn("画作", await self.recall("那我昨天私聊说了什么"))
        self.store.set_settings({"share_same_user": True})
        self.store.set_settings({"share_raw": False})
        self.assertNotIn("画作", await self.recall("那我昨天私聊说了什么"))

    async def group_request(self, text, *, mid="group-test", chain=None, **kwargs):
        event = Event(mid=mid, text=text, **kwargs)
        event.message_obj.message = [At("b1"), Plain(text)] if chain is None else chain
        req = SimpleNamespace(system_prompt="人格")
        await self.plugin.on_llm_request(event, req)
        panel = await self.call("injections")
        item = panel["items"][0]
        self.assertEqual(req.system_prompt, "人格" + item["injected_text"])
        return item

    async def test_only_the_explicit_sender_can_release_a_bounded_dm_quote(self):
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        for i, text in enumerate(("旧的安排", "颜色选蓝灰", "周五看展")):
            dm = Event(group="", cid="dm", mid=str(i), text=text)
            dm.reply("不在授权范围的回复")
            await self.plugin.after_message_sent(dm)
        await self.plugin.on_private_message(
            Event(group="", user="bob", mid="b", text="旁人的安排")
        )
        ask = "我刚才在私聊说了什么？可以在群里公开"
        item = await self.group_request(ask)
        self.assertIn("仅本轮允许公开", item["disclosure"])
        self.assertIn("周五看展", item["injected_text"])
        self.assertEqual([r["layer"] for r in item["results"]], ["private"])
        self.assertNotIn("不公开", item["injected_text"])
        for other in ("颜色选蓝灰", "旁人的安排", "旧的安排", "不在授权范围的回复"):
            self.assertNotIn(other, item["injected_text"])
        await self.plugin.after_message_sent(Event(mid="group-test", text=ask))
        follow = await self.group_request("还有呢", mid="more")
        self.assertNotIn("仅本轮允许公开", follow["disclosure"])
        self.assertNotIn("本人明确授权", follow["injected_text"])
        self.assertEqual(self.ctx.calls, 0)

    async def test_dm_disclosure_is_not_implied_by_a_quote_or_history(self):
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        await self.plugin.on_private_message(
            Event(group="", cid="dm", text="海报蓝灰色")
        )
        ask = "在群里公开：我刚才在私聊说了什么？"
        for chain in ([], [At("bob"), Plain(ask)], [object(), Plain(ask)],
                      [Plain("不" + ask)]):
            item = await self.group_request(ask, chain=chain)
            self.assertNotIn("海报蓝灰色", item["injected_text"])
            self.assertIn("未授权", item["disclosure"])
        for other in ({"persona": "另一人格"}, {"user": "bob"}):
            item = await self.group_request(ask, **other)
            self.assertNotIn("海报蓝灰色", item["injected_text"])
            self.assertNotIn("仅本轮允许公开", item["disclosure"])
        normal = await self.group_request("我刚才在私聊说了什么")
        self.assertIn("不公开私聊", normal["injected_text"])
        self.assertEqual(normal["results"][0]["layer"], "private")
        self.assertIn("不公开私聊", normal["disclosure"])
        for text in (
            "我在私聊说了什么", "他刚才私聊说了什么？可以在群里公开",
            "你可以在群里公开我的私聊吗", "我刚才私聊说了什么？不可以在群里公开",
            "别在群里公开我的私聊", "他说：" + ask, f"「{ask}」", "如果" + ask,
            "在群里公开我的私聊和她的私聊", ask + "但是别说细节", "请在群里公开我的六条私聊",
            "公开", "可以在群里公开", "请在群里公开我最近15条私聊原话",
        ):
            self.assertIsNone(main.public_quote_request(text), text)
        self.assertNotIn("本人明确授权", await self.recall(ask))
        for username in ("", None, "api_key:demo"):
            with patch.object(main, "request", SimpleNamespace(username=username)):
                self.assertFalse((await self.plugin.api_injections())["ok"])

    async def test_public_dm_bounds_and_switches(self):
        ask = "请在群里复述我最近两条私聊原话"
        for i, text in enumerate(("不在范围", "先看海报", "再看画展")):
            await self.plugin.on_private_message(
                Event(group="", cid="dm", mid=f"a{i}", text=text)
            )
        self.plugin._recent.clear()
        for same, raw in ((False, False), (True, False), (False, True)):
            self.store.set_settings({"share_raw": raw, "share_same_user": same})
            item = await self.group_request(ask)
            self.assertIn("未开启", item["disclosure"])
            self.assertFalse(item["results"])
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        item = await self.group_request(ask)
        self.assertEqual([r["fields"][3] for r in item["results"]], ["先看海报", "再看画展"])
        self.assertNotIn("不在范围", item["injected_text"])
        await self.plugin.on_private_message(
            Event(group="", cid="dm", mid="s", text="验证码请保密")
        )
        item = await self.group_request("把我刚才私聊说的原话发到群里")
        self.assertIn("敏感", item["disclosure"])
        self.assertFalse(item["results"])
        self.assertNotIn("验证码", str(item))
        self.assertNotIn("再看画展", str(item))
        self.assertEqual(self.ctx.calls, 0)

    async def test_rephrased_questions_and_ellipses_keep_the_original_source(self):
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        dm = Event(group="", cid="dm", mid="a", text="看展先去二楼")
        await self.plugin.on_private_message(dm)
        await self.plugin.on_private_message(
            Event(group="", user="bob", mid="b", text="旁人的私聊")
        )
        for i, text in enumerate(
            ("知道私聊里面我说了什么吗", "比如呢", "说你确认到的记录是什么")
        ):
            e = Event(mid=f"q{i}", text=text)
            req = SimpleNamespace(system_prompt="")
            await self.plugin.on_llm_request(e, req)
            self.assertIn("本人原话", req.system_prompt)
            self.assertIn("看展先去二楼", req.system_prompt)
            self.assertNotIn("旁人的私聊", req.system_prompt)
            self.assertNotIn("记忆以外的新发言", req.system_prompt)
            e.reply("有记录")
            await self.plugin.after_message_sent(e)
            if i == 0:
                await self.plugin.on_private_message(
                    Event(group="", cid="dm", mid="new", text="记忆以外的新发言")
                )
        await self.plugin.after_message_sent(
            Event(mid="newtopic", text="我们讨论一下陶艺")
        )
        self.assertNotIn("【本人原话", await self.recall("比如呢"))
        self.assertEqual(self.ctx.calls, 0)

    async def test_channel_visibility_uses_available_messages_without_claiming_full_access(
        self,
    ):
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        now = [1234.0]
        self.plugin._recent.clock = lambda: now[0]
        await self.plugin.after_message_sent(Event(mid="src", text="把封面改成蓝色"))
        now[0] += 36
        for i, question in enumerate(
            (
                "现在试试看能看到群聊内容了吗",
                "群消息，现在你那边读得到不？",
                "看得到之前在群里面的聊天记录么",
                "群里头，刚才我到底发了些啥呀",
            )
        ):
            tools = object()
            req = SimpleNamespace(system_prompt="", func_tool=tools)
            await self.plugin.on_llm_request(
                Event(group="", cid="dm", mid=f"dm{i}", text=question), req
            )
            self.assertIn("把封面改成蓝色", req.system_prompt)
            self.assertIn("即时上下文", req.system_prompt)
            self.assertIs(req.func_tool, tools)
            if i < 3:
                self.assertIn("完整群记录", req.system_prompt)
        self.assertEqual(self.ctx.calls, 0)

    async def test_followup_keeps_last_channel_and_date_without_live_cache(self):
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        await self.plugin.on_private_message(
            Event(group="", cid="dm", mid="prev", text="看展先去东门")
        )
        with self.store.db:
            self.store.db.execute(
                "UPDATE episodes SET created_at=?", (time.time() - 86400,)
            )
        for n, text in enumerate(("昨天我跟你说了啥", "那私聊呢", "嗯", "比如呢")):
            await self.plugin.after_message_sent(Event(mid=f"anchor{n}", text=text))
        await self.plugin.on_private_message(
            Event(group="", cid="dm", mid="next", text="换成西门")
        )
        text = await self.recall("说你确认到的记录是什么")
        self.assertIn("看展先去东门", text)
        self.assertNotIn("换成西门", text)
        self.assertNotIn("东门", await self.recall("比如呢", cid="different"))
        self.assertNotIn("东门", await self.recall("比如呢", user_id="bob"))
        with self.store.db:
            self.store.db.execute("UPDATE episodes SET created_at=created_at-301")
        self.assertNotIn("【本人原话", await self.recall("比如呢"))

    def test_speech_intent_does_not_capture_topics_or_other_people(self):
        for text in (
            "知道我在说什么吗",
            "我说的画怎么样",
            "我发的消息是什么意思",
            "我想问你知道我喜欢什么吗",
            "你记得我在私聊喜欢什么吗",
            "能看到小明在群里发的消息吗",
            "别人私聊说了什么",
            "群聊里小明问了你什么",
            "群里你问了什么",
            "私聊问了你什么颜色的画好看吗",
            "群里大家聊了什么",
            "我们明天聊什么",
            "我们接下来在群里聊什么",
            "我想知道群里今天吃什么",
            "能看到群公告吗",
            "她昨天在群里说的什么",
            "请翻译「我在群里说啥」",
            "把群聊记录导出给我",
            "我说的画好看吗",
        ):
            self.assertIsNone(speech_query(text), text)
        for text in ("群聊问了你什么", "我在群聊问了你什么", "刚刚在群里问你啥来着？"):
            self.assertEqual(speech_query(text).channel, "group", text)
        for text in ("刚才在私聊我们说了什么", "刚才我们在群里聊到了哪", "群里刚才聊啥了"):
            self.assertTrue(speech_query(text).dialogue, text)
        for prefix in ("昨天我跟你", "我刚才", "私聊里我", "群里头我"):
            for suffix in ("讲了些啥呀", "说过什么来着", "提了哪些问题"):
                target = speech_query(prefix + suffix)
                self.assertIsNotNone(target, prefix + suffix)
                self.assertFalse(target.follow)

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

    async def test_manual_toggle_recovers_opinion_vote_without_inheriting_pin(self):
        await self.ready()
        v = next(o for o in self.store.opinions() if o["kind"] == "other_view")
        for policy, confidence, core in (
            ("pinned", 0.5, True),
            ("auto", 0.5, False),
            ("excluded", 0.95, False),
            ("auto", 0.95, True),
        ):
            response = await self.call(
                "edit", {**v, "core_policy": policy, "confidence": confidence}
            )
            self.assertTrue(response["ok"], response)
            v = self.store.opinion(v["id"])
            self.assertEqual(v["is_core"], core)
            ids = [
                m["id"]
                for m in (await self.plugin.search("你好", self.e.session(), 6, 3200))[
                    "results"
                ]
            ]
            self.assertEqual(v["id"] in ids, core)
        response = await self.call("detail", query={"id": v["id"]})
        self.assertTrue(response["core_changes"])
        self.assertIn("人格", response["item"]["core_reason"])

    async def test_import_challenge_only_retires_old_record_and_can_restore_it(self):
        from astrbot_plugin_perspective_memory.ledger import SCOPE
        from test_companion_import import BASE, CompanionMigration, P, portable

        imp = CompanionMigration()
        imp.store = self.store
        imp.folder = self.plugin.data_dir
        entry = dict(
            BASE, importance=0.95, metadata={"core_memory": True, "persona_id": P[0]}
        )
        self.assertEqual(
            imp.import_rows(source="jsonl", file=portable(entry))["core"], 1
        )
        m = self.store.listing()[0][0]
        for role, text in [("user", "我不再喜欢桂花乌龙了"), ("assistant", "记住了")]:
            self.store.record_episode(
                dict(
                    zip(SCOPE, P),
                    event_key=role,
                    scope="private",
                    role=role,
                    content=text,
                    speaker_id=P[4] if role == "user" else P[2],
                    turn_key="correction",
                )
            )

        def answer(prompt):
            data = json.loads(prompt)
            self.assertTrue(data["current_memories"][0]["imported"])
            self.assertNotIn(BASE["evidence"], prompt)
            e = data["episodes"][0]
            review = {
                "id": m["id"],
                "decision": "supersede",
                "evidence_ids": [e["id"]],
                "quote": e["content"],
                "reason": "他亲口告诉我不喜欢了",
            }
            return json.dumps({"updates": [], "core_reviews": [review]})

        self.ctx.reply_factory = answer
        self.assertTrue((await self.plugin.run_nightly())["ok"])
        detail = await self.call("detail", query={"id": m["id"]})
        self.assertEqual(detail["item"]["status"], "archived")
        self.assertEqual(detail["core_changes"][0]["evidence_ids"], [2])
        self.assertNotIn(BASE["content"], imp.recall())
        restored = self.store.change_memory(
            m["id"],
            detail["item"]["updated_at"],
            {},
            detail["versions"][0]["id"],
        )
        self.assertTrue(restored["is_core"])
        self.assertIn(BASE["content"], imp.recall())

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

    async def test_companion_uses_recent_group_within_budget_and_logs_actual_reads(self):
        clock = [100.0]
        self.plugin._recent.clock = lambda: clock[0]
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        self.e.reply("我选那只青瓷杯")
        await self.plugin.after_message_sent(self.e)
        await self.plugin.on_group_message(Event(mid="aside", text="旁观的闲谈"))
        await self.plugin.after_message_sent(Event(user="bob", text="别人的秘密"))
        dm = Event(group="", cid="dm")
        bridge = self.plugin.perspective_memory.for_conversation("dm")
        options = {
            "query": "重要核心记忆，以及与当前话题和有效任务相关的经历与观点",
            "session_context": dm.session(recent_proactive=True, recent_mid="companion:abc"),
        }
        clock[0] += 1200
        preview = await bridge.compose_context(**options, touch=False)
        self.assertIn("我选那只青瓷杯", preview)
        self.assertNotIn("旁观的闲谈", preview)
        self.assertNotIn("别人的秘密", preview)
        self.assertFalse(self.plugin._injection_log)
        self.assertLessEqual(len(await bridge.compose_context(**options, max_chars=110, touch=False)), 110)
        actual = await bridge.compose_context(**options)
        self.assertEqual(actual, preview)
        entry, = (await self.call("injections"))["items"]
        self.assertEqual(entry["origin"], "autonomous_companion")
        self.assertEqual(entry["injected_text"], actual)
        self.assertEqual(entry["results"][0]["layer"], "group")
        self.assertLessEqual(entry["live_tokens"], 800)
        self.assertEqual(entry["chars"], len(actual))
        self.assertNotIn(options["query"], str(entry))
        self.assertIn("已回应", actual)
        options["session_context"]["recent_history"] = [
            {"role": "user", "content": self.e.text},
            {"role": "assistant", "content": "我选那只青瓷杯"},
        ]
        self.assertNotIn("青瓷杯", await bridge.compose_context(**options, touch=False))
        options["session_context"]["recent_history"] = []
        for key in ("share_raw", "share_same_user"):
            self.store.set_settings({key: False})
            self.assertNotIn("青瓷杯", await bridge.compose_context(**options, touch=False))
            self.store.set_settings({key: True})
        clock[0] += 601
        self.assertEqual(len((await self.call("injections"))["items"]), 1)
        self.assertIn("青瓷杯", await bridge.compose_context(**options, touch=False))
        clock[0] += 12 * 3600 - 1801
        self.assertFalse((await self.call("injections"))["items"])
        self.assertNotIn("青瓷杯", await bridge.compose_context(**options, touch=False))
        self.assertEqual(self.ctx.calls, 0)

    async def test_companion_delivery_can_be_continued_but_never_as_user_speech(self):
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        dm = Event(group="")
        bridge = self.plugin.perspective_memory.for_conversation("c1")
        for mid, content in (("1", "我想带你去看展"), ("2", "有两个展馆可选"), ("2", "有两个展馆可选")):
            await bridge.record_visible_turn(
                role="assistant", content=content, scope="private",
                session_id=dm.unified_msg_origin, user_id=dm.user,
                metadata={"bot_id": "b1", "persona_id": "香夜梨", "turn_key": "run"},
                message_id=mid,
            )
        self.assertEqual(self.store.episode_count(), 2)
        for restart in (False, True):
            if restart:
                self.plugin._recent.rooms.clear()
                await self.plugin.initialize()
            block = self.plugin._recent.select(self.e.session(), "继续", touch=False)
            self.assertEqual(block.text.count("有两个展馆可选"), 1)
            self.assertIn("我想带你去看展", block.text)
            self.assertIn("不复述私聊", block.text)
            self.assertTrue(all(row["fields"][2] == "我" for row in block.rows))
            for other in (Event(user="bob"), Event(persona="其他人格")):
                self.assertFalse(self.plugin._recent.select(other.session(), "继续").text)
            self.assertNotIn("展馆", self.plugin._recent.select(self.e.session(), "我在私聊说了什么").text)
            req = SimpleNamespace(system_prompt="")
            await self.plugin.on_llm_request(
                Event(mid=f"view-{restart}", text="我们刚才在私聊聊了什么"), req
            )
            self.assertIn("有两个展馆可选", req.system_prompt)
            trace = self.plugin._injection_log[0]
            self.assertTrue(all(r["fields"][2] == "机器人" for r in trace["results"]))
            self.assertEqual(trace["context"], req.system_prompt)
            self.assertEqual(self.store.episode_count(), 2)
        self.assertEqual(self.ctx.calls, 0)

    async def test_companion_prefers_newer_local_chat_and_respects_a_shorter_window(self):
        self.store.set_settings({"share_raw": True, "share_same_user": True})
        tick = [1000.0]
        self.plugin._recent.clock = lambda: tick[0]
        dm = Event(group="", cid="dm")
        bridge = self.plugin.perspective_memory.for_conversation("dm")
        ctx = dm.session(recent_proactive=True, recent_mid="companion:abc")
        await self.plugin.after_message_sent(self.e)
        tick[0] += 30
        # An opted-out user keeps the shorter direct window after an upgrade.
        short = {**main.DEFAULTS, "live_user_minutes": 1, "live_thread_minutes": 0}
        self.plugin._recent.configure(short)
        self.assertIn("晚霞", await bridge.compose_context(query="重要核心记忆", session_context=ctx))
        tick[0] += 31
        self.assertNotIn("晚霞", await bridge.compose_context(query="重要核心记忆", session_context=ctx))
        self.plugin._recent.configure(main.DEFAULTS)
        await self.plugin.after_message_sent(Event(mid="new", text="蓝色陶瓷杯"))
        tick[0] += 20
        await self.plugin.on_private_message(Event(group="", cid="dm", text="聊别的吧"))
        self.assertNotIn("蓝色陶瓷杯", await bridge.compose_context(query="重要核心记忆", session_context=ctx))
        self.assertEqual(self.ctx.calls, 0)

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
