"""Exercise speaker attribution and follow-ups through the real memory hooks."""

import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from test_integration import Event, FakeNightContext, PerspectiveMemoryPlugin, main

# isort: split
from astrbot_plugin_perspective_memory.retrieval import assistant_query


def test_speaker_and_tense_stay_distinct_from_the_user_and_future_requests():
    for question in (
        "你还记得你在群里刚刚说的那句话吗",
        "刚才在群里你给我的回复是什么？",
        "你刚在群里发的消息是什么",
        "复述一下你刚才在群里说的原话",
        "你在群聊里面怎么回我的",
    ):
        assert assistant_query(question).channel == "group", question
    for other in (
        "你记得我刚才在群里问了你什么吗",
        "刚刚在群里问你啥来着",
        "你刚才在群里对别人说了啥",
        "你帮我查查小明在群里说了什么",
        "你觉得小明刚在群里说了什么",
        "你刚在群里让我说了什么",
        "你记得我在群里问你什么了吗",
        "我们在群里刚聊了什么",
        "我跟你在群里说的是什么",
        "你明天在群里打算说什么",
        "你在群里怎么回复我？",
        "你刚在群里说的是什么意思",
        "翻译「你在群里说了什么」",
        "你刚才在群里和私聊都说了什么",
    ):
        assert assistant_query(other) is None, other


class ReplyContinuity(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.ctx = FakeNightContext(None)
        self.ctx.register_web_api = lambda *_: None
        with patch.object(main.StarTools, "get_data_dir", return_value=folder.name):
            self.plugin = PerspectiveMemoryPlugin(
                self.ctx, {"share_raw": True, "share_same_user": True}
            )
        self.addAsyncCleanup(self.plugin.terminate)
        self.now = 1000.0
        self.plugin._recent.clock = lambda: self.now
        self.answer = "我们在东门碰头"
        self.group = Event(mid="group", text="在哪里见面？")
        self.group.reply(self.answer)
        await self.plugin.on_group_message(self.group)
        await self.plugin.after_message_sent(self.group)

    async def ask(self, text, **changes):
        self.now += 1
        event = Event(
            **{"group": "", "cid": "dm", "mid": str(self.now), "text": text, **changes}
        )
        if event.is_private_chat():
            await self.plugin.on_private_message(event)
        else:
            await self.plugin.on_group_message(event)
        req = SimpleNamespace(system_prompt="人格", contexts=[])
        await self.plugin.on_llm_request(event, req)
        log = self.plugin._injection_log[0]
        self.assertEqual(req.system_prompt, "人格" + log["injected_text"])
        self.assertLessEqual(log["live_tokens"], log["live_limit"])
        return log

    async def test_unanswered_tail_and_silent_dm_do_not_lose_the_reply(self):
        for i, text in enumerate(("有点意外", "唉")):
            self.now += 5
            await self.plugin.on_group_message(Event(mid=f"tail{i}", text=text))
        for i, text in enumerate(
            ("知道你群里刚说了什么吗", "？", "你应该知道才对啊", "那你怎么回我的")
        ):
            log = await self.ask(text)
            self.assertEqual(log["injected_text"].count(self.answer), 1, text)
            self.assertIn("机器人", log["paths"]["source"])
            self.assertEqual(log["results"][-1]["fields"][2:], ["机器人", self.answer])
            self.assertNotIn("后来补发", log["injected_text"])
            self.assertNotIn("别的群", log["injected_text"])
            if i == 0:
                self.group.reply("后来补发")
                await self.plugin.after_message_sent(self.group)
                other = Event(group="g2", mid="next", text="换个地方吗")
                other.reply("别的群另约时间")
                await self.plugin.after_message_sent(other)
        self.assertEqual(self.ctx.calls, 0)

    async def test_name_ellipsis_and_perspective_change_keep_one_exchange(self):
        for question in (
            "梨，你刚才在群里说了什么",
            "你还记得刚刚在群里怎么回我的吗",
            "你还记不记得自己刚刚在群里说过啥",
            "群里最后一句你说的什么",
        ):
            for text in (question, "？", "你应该知道才对啊"):
                log = await self.ask(text)
                self.assertIn("群聊机器人回复", log["paths"]["source"], text)
                self.assertEqual(log["injected_text"].count(self.answer), 1, text)
            for text in ("那我说了什么", "原话呢"):
                log = await self.ask(text)
                self.assertEqual(
                    [row["fields"][3] for row in log["results"]], [self.group.text]
                )
            log = await self.ask("那你呢？")
            self.assertIn(self.answer, log["injected_text"])
            self.assertNotIn(question, log["injected_text"])
            await self.ask("你饿吗")
        self.assertEqual(self.ctx.calls, 0)

    async def test_followup_does_not_switch_rooms_after_another_group_reply(self):
        await self.ask("知道你群里刚说了什么吗")
        self.now += 65
        other = Event(group="g2", mid="b", cid="c2", text="你选哪个好")
        other.reply("只属于第二个群")
        await self.plugin.after_message_sent(other)
        for text in ("我问的是你说的", "那你说说看", "刚才你在群里说的那句呢", "？"):
            log = await self.ask(text)
            self.assertIn(self.answer, log["injected_text"], text)
            self.assertNotIn("只属于第二个群", log["injected_text"], text)
        await self.ask("你吃饭了")
        self.assertFalse((await self.ask("？"))["results"])

    async def test_cross_group_overlap_cannot_import_someone_elses_turn(self):
        event = Event(mid="aa", text="松林聚会周末骑马")
        event.reply("松林聚会在西门，穿牛仔衣")
        await self.plugin.after_message_sent(event)
        await self.plugin.on_group_message(Event(mid="bb", user="bob", text="天气不错"))
        for user in ("bob", "alice"):
            log = await self.ask(
                "松林聚会周末骑马要穿什么衣服？", group="g2", cid="c2", user=user
            )
            self.assertNotIn("牛仔衣", log["injected_text"])
            self.assertFalse(
                any("其他群" in row["fields"][0] for row in log["results"])
            )
        log = await self.ask(
            "松林聚会周末骑马要穿什么衣服？", group="g", cid="c1", user="bob"
        )
        self.assertIn("牛仔衣", log["injected_text"])

    async def test_all_live_paths_obey_the_same_switches_in_both_directions(self):
        dm = Event(group="", cid="dm", mid="private", text="私下约在紫藤花架旁")
        dm.reply("我带一本私聊画册")
        await self.plugin.after_message_sent(dm)
        for key in ("share_raw", "share_same_user"):
            self.plugin.store.set_settings({key: False})
            for q in (
                "我们刚才在私聊聊了什么",
                "我刚才在私聊说了什么",
                "刚才说的紫藤花呢",
                "然后呢",
            ):
                log = await self.ask(q, group="g2", cid="c2")
                self.assertNotIn("紫藤花架", log["injected_text"], q)
                self.assertNotIn("私聊画册", log["injected_text"], q)
            for q in ("我在群里说了什么", "刚才说的东门呢", "你刚在群里说了什么"):
                log = await self.ask(q)
                self.assertNotIn(self.answer, log["injected_text"])
                self.assertNotIn(self.group.text, log["injected_text"])
            self.plugin.store.set_settings({key: True})
        log = await self.ask("我们刚才在私聊聊了什么", group="g2", cid="c2")
        self.assertIn("紫藤花架", log["injected_text"])
        self.assertIn("不公开私聊", log["injected_text"])
        log = await self.ask("我们刚才在私聊聊了什么", group="g2", cid="c2", user="bob")
        self.assertNotIn("紫藤花架", log["injected_text"])

    async def test_implicit_handoff_is_anchored_even_without_a_recall_question(self):
        log = await self.ask("就定那个地方吧")
        self.assertIn(self.answer, log["injected_text"])
        self.now += 70
        e = Event(group="g2", cid="c2", mid="later", text="另一个计划")
        e.reply("另一个群的内容")
        await self.plugin.after_message_sent(e)
        for query in ("？", "再说一遍", "那你呢？"):
            log = await self.ask(query)
            self.assertIn(self.answer, log["injected_text"])
            self.assertNotIn("另一个群的内容", log["injected_text"])
        self.now += 230
        self.assertFalse((await self.ask("？"))["results"])

    async def test_followup_recovers_scoped_original_even_if_cache_has_only_a_reaction(
        self,
    ):
        self.plugin._recent.rooms.clear()
        await self.plugin.on_group_message(Event(mid="passive", text="好的"))
        for text in ("我在群里问了什么", "？"):
            log = await self.ask(text)
            self.assertIn(self.group.text, log["injected_text"])
            self.assertNotIn(self.answer, log["injected_text"])
        self.plugin.store.set_settings({"share_raw": False})
        self.assertNotIn(self.group.text, (await self.ask("？"))["injected_text"])

    async def test_scope_consent_and_uncertain_source(self):
        for key in ("share_same_user", "share_raw"):
            self.plugin.store.set_settings({key: False})
            log = await self.ask("你刚才在群里说了什么？")
            self.assertNotIn(self.answer, log["injected_text"])
            self.plugin.store.set_settings({key: True})
        for change in ({"user": "bob"}, {"persona": "另一个人格"}, {"group": "g2"}):
            log = await self.ask("你在群里怎么回复我的？", **change)
            self.assertNotIn(self.answer, log["injected_text"])
        other = Event(group="g2", mid="other")
        other.reply("另外一个群的回复")
        await self.plugin.after_message_sent(other)
        log = await self.ask("知道你群里刚说了什么吗")
        self.assertFalse(log["results"])
        self.assertFalse((await self.ask("？"))["results"])
        # The two actual replies remain ambiguous after a later reaction.
        self.now += 80
        await self.plugin.on_group_message(Event(mid="reaction", text="唉"))
        log = await self.ask("知道你群里刚说了什么吗")
        self.assertFalse(log["results"])

    async def test_followup_never_renews_or_moves_to_another_branch(self):
        initial = await self.ask("群里你刚刚回了我什么？")
        self.assertIn(self.answer, initial["injected_text"])
        self.now += 297
        self.assertIn(self.answer, (await self.ask("再说一遍"))["injected_text"])
        self.now += 1
        for text in ("？", "你应该知道才对啊", "再说一遍"):
            self.assertNotIn(self.answer, (await self.ask(text))["injected_text"])
        await self.ask("你在群里说了啥")
        self.assertNotIn(
            self.answer, (await self.ask("？", cid="else"))["injected_text"]
        )
        await self.ask("你在群里说了啥")
        changed = Event(cid="new", mid="new")
        changed.reply("新分支")
        await self.plugin.after_message_sent(changed)
        self.assertFalse((await self.ask("？"))["results"])
        await self.ask("你在群里说了啥")
        await self.ask("换个话题")
        self.assertFalse((await self.ask("？"))["results"])

    async def test_permission_revocation_and_private_replies_in_a_group(self):
        private = Event(group="", cid="dm", mid="private")
        private.reply("只在私聊说过")
        await self.plugin.after_message_sent(private)
        log = await self.ask("你刚才在私聊怎么回复我的？", group="g", cid="c1")
        self.assertFalse(log["results"])
        first = await self.ask("你在群里刚才说了什么")
        self.assertIn(self.answer, first["injected_text"])
        self.plugin.store.set_settings({"share_raw": False})
        self.assertNotIn(self.answer, (await self.ask("？"))["injected_text"])
        self.plugin.store.set_settings({"share_raw": True})
        self.assertNotIn(self.answer, (await self.ask("？"))["injected_text"])

    async def test_only_an_actual_reply_counts_and_the_original_window_still_expires(
        self,
    ):
        self.now += 1790
        for kind, chunk in (
            ("notice", None),
            ("message_sent", None),
            ("message", "tool_result"),
        ):
            event = Event(mid=kind, text="后来发的消息")
            event.message_obj.raw_message = {"post_type": kind}
            event.reply("不应作为回答", chunk=chunk)
            await self.plugin.on_group_message(event)
            await self.plugin.after_message_sent(event)
        log = await self.ask("你刚才在群里回了啥")
        self.assertIn(self.answer, log["injected_text"])
        self.assertNotIn("不应作为回答", log["injected_text"])
        self.now += 10
        self.assertFalse((await self.ask("？"))["results"])
        self.assertFalse((await self.ask("你刚才在群里回了啥"))["results"])

    async def test_tiny_budget_prefers_the_actual_last_reply_over_reactions(self):
        self.plugin._recent.configure({**main.LIVE_DEFAULTS, "live_tokens": 100})
        self.now += 1
        event = Event(mid="long", text="长问题" * 110)
        event.reply("一段很长的回复" * 60)
        await self.plugin.after_message_sent(event)
        self.now += 1
        event.reply("最后定在西门")
        await self.plugin.after_message_sent(event)
        for i in range(15):
            await self.plugin.on_group_message(Event(mid=f"r{i}", text="好呀"))
        for query in ("你刚在群里是怎么回答我的", "原话呢"):
            log = await self.ask(query)
            self.assertIn("最后定在西门", log["injected_text"])
            self.assertNotIn(self.answer, log["injected_text"])

    async def test_background_uses_an_answer_in_the_same_burst_only(self):
        self.now += 8
        await self.plugin.on_group_message(Event(mid="tail", text="唉"))
        log = await self.ask("还需要补充细节吗？")
        self.assertIn(self.answer, log["injected_text"])
        self.assertEqual(log["results"][-1]["reasons"], ["近期对话"])
        self.now += 40
        await self.plugin.on_group_message(Event(mid="new", text="另一件事"))
        log = await self.ask("还需要补充细节吗？")
        self.assertNotIn(self.answer, log["injected_text"])

    async def test_no_standalone_question_or_wrong_speaker_can_claim_a_reply(self):
        self.assertNotIn(self.answer, (await self.ask("？"))["injected_text"])
        for text in ("我在群里问了你什么", "你记得我在群里说了什么吗"):
            log = await self.ask(text)
            self.assertIn(self.group.text, log["injected_text"])
            self.assertNotIn(self.answer, log["injected_text"])
        for text in ("我们刚才在群里聊了什么", "群里你刚才说了什么"):
            self.assertIn(self.answer, (await self.ask(text))["injected_text"])
        await self.ask("你饿吗")
        self.assertNotIn(self.answer, (await self.ask("？"))["injected_text"])
        await self.ask("你在群里说了啥")
        await self.ask("我想知道这道菜怎么做")
        self.assertNotIn(self.answer, (await self.ask("？"))["injected_text"])
