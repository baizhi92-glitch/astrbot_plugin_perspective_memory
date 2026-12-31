"""Offline speaker attribution and display-name privacy regressions."""

import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from test_integration import Event, candidate
from test_logic import FakeNightContext, PerspectiveMemoryPlugin
from test_memories import record

# isort: split
from astrbot_plugin_perspective_memory import main
from astrbot_plugin_perspective_memory.attribution import PARTNER, bind_speakers
from astrbot_plugin_perspective_memory.reflection import boundary


class AttributionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ctx = FakeNightContext(None)
        self.ctx.register_web_api = lambda *_: None
        self.ctx.persona_manager = SimpleNamespace(
            personas_v3=[{"name": "香夜梨", "prompt": "我的老朋友叫清。"}]
        )
        with patch.object(main.StarTools, "get_data_dir", return_value=self.tmp.name):
            self.plugin = PerspectiveMemoryPlugin(self.ctx)
        self.store = self.plugin.store

    async def asyncTearDown(self):
        await self.plugin.terminate()
        self.tmp.cleanup()

    async def tell(self, name, user, text, mid):
        e = Event(user=user, text=text, mid=mid)
        e.get_sender_name = lambda: name
        e.reply("我也想看看。")
        await self.plugin.after_message_sent(e)
        return e

    async def test_invented_partner_corrected_without_reassigning_core_or_group(self):
        self.store.set_settings({"share_same_user": True, "share_raw": True})
        reader = await self.tell("清", "reader", "今天放假", "a")
        await self.tell("星野42", "artist", "我刚画了灯塔", "b")

        def reply(prompt):
            self.assertNotIn("星野42", prompt)
            self.assertNotIn("artist", prompt)
            self.assertIn(PARTNER, self.ctx.system_prompt)
            user = json.loads(prompt)["episodes"][0]
            if "灯塔" not in user["content"]:
                return '{"memories":[]}'
            return json.dumps(
                {
                    "memories": [
                        record(
                            user,
                            kind="event",
                            slot="",
                            subject="清的灯塔",
                            claim="清说刚画了灯塔",
                            narrative="清说画了灯塔，我才看清。清提到灯塔让我想起了《清的画》。",
                            reason="我听清说起了灯塔。",
                            tags=["清", "灯塔"],
                        )
                    ]
                }
            )

        self.ctx.reply_factory = reply
        self.assertTrue((await self.plugin.run_memories())["ok"])
        (item,) = self.store.listing()[0]
        self.assertEqual(item["user_id"], "artist")
        self.assertTrue(item["is_core"])
        self.assertEqual(item["subject"], "星野42的灯塔")
        self.assertEqual(item["claim"], "星野42说刚画了灯塔")
        self.assertEqual(item["tags"], ["星野42", "灯塔"])
        self.assertEqual(
            item["narrative"],
            "星野42说画了灯塔，我才看清。星野42提到灯塔让我想起了《清的画》。",
        )
        self.assertEqual(item["reason"], "我听星野42说起了灯塔。")
        self.assertEqual(
            self.store.evidence(item["evidence_ids"])[0]["content"], "我刚画了灯塔"
        )
        shared = await self.plugin.compose_context(
            query="你好", session_context=reader.session()
        )
        self.assertIn("星野42的灯塔", shared)
        self.assertNotIn("清说画了灯塔", shared)
        self.assertEqual(
            await self.plugin.compose_context(
                query="灯塔", session_context=Event(user="reader", group="").session()
            ),
            "",
        )
        self.assertEqual(self.ctx.calls, 2)

        # A correction must be reversible without becoming a source for recall.
        original = {**item, "claim": "清说刚画了灯塔", "_wrong_speaker": True}
        with self.store.transaction():
            self.store._archive_memory(original, "更正称呼", item["updated_at"])
        (version,) = self.store.memory_history(item["id"])
        self.assertEqual(version["snapshot"]["claim"], original["claim"])
        found = self.store.scoped_candidates(boundary(item), False, [], history=True)
        self.assertEqual([r["claim"] for r in found], [item["claim"]])
        restored = self.store.change_memory(
            item["id"], item["updated_at"], {}, restore_id=version["id"]
        )
        self.assertEqual(restored["claim"], original["claim"])
        self.assertEqual(restored["user_id"], item["user_id"])

    async def test_per_evidence_binding_in_dense_night_and_prior_redaction(self):
        for i in range(6):
            name, user = ("星野42", "artist") if i % 2 else ("桥下", "poet")
            await self.tell(name, user, "我喜欢灯塔的暖光", str(i))

        def reply(prompt):
            self.assertNotIn("桥下", prompt)
            self.assertNotIn("星野42", prompt)
            body = json.loads(prompt)
            if "sessions" not in body:
                e = body["episodes"][0]
                return json.dumps(
                    {
                        "memories": [
                            record(
                                e,
                                kind="event",
                                subject=PARTNER + "的灯塔",
                                claim=PARTNER + "喜欢灯塔的暖光",
                                tags=[PARTNER, "灯塔"],
                                slot="",
                                narrative="我记得" + PARTNER + "提过暖光。",
                            )
                        ]
                    }
                )
            self.assertEqual(len(body["current_memories"]), 2)
            self.assertEqual(len(body["sessions"]), 2)
            changes = []
            for row in body["episodes"][:4:2]:
                group = body["sessions"][row["session"]]
                changes.append(
                    candidate(
                        dict(
                            row,
                            speaker_id=group["partner"],
                            audience_key=group["audience_key"],
                        ),
                        subject="灯塔",
                        claim=PARTNER + "喜欢暖光",
                        quote="喜欢灯塔",
                        narrative="我听" + PARTNER + "说过喜欢暖光。",
                    )
                )
            return json.dumps({"updates": changes})

        self.ctx.reply_factory = reply
        self.assertTrue((await self.plugin.run_memories())["ok"])
        self.assertTrue((await self.plugin.run_nightly())["ok"])
        self.assertEqual(self.ctx.calls, 3)
        self.assertEqual(len(self.store.opinions()), 2)
        for item in self.store.opinions() + self.store.listing()[0]:
            speaker = self.store.evidence(item["evidence_ids"])[0]["speaker_name"]
            self.assertIn(speaker, item["claim"])
            self.assertIn(speaker, item["narrative"])
            self.assertNotIn(PARTNER, json.dumps(item, ensure_ascii=False))

    def test_third_party_and_unsafe_or_missing_display_names(self):
        row = {
            "id": 11,
            "role": "user",
            "speaker_id": "a1",
            "user_id": "a1",
            "speaker_name": "海风",
            "content": "我看见小北在画画",
        }
        for nick, expected in [
            ("海风", "海风"),
            ("", "对方"),
            ("a1", "对方"),
            ("None", "对方"),
            ("1234", "对方"),
            ("<bad>", "对方"),
            ("12\nabc", "对方"),
        ]:
            item = {
                "evidence_ids": [11],
                "kind": "summary",
                "subject": "小北的画",
                "claim": "小北说画还没画完",
                "narrative": "我和" + PARTNER + "聊到了小北。",
                "tags": ["小北", PARTNER],
            }
            bind_speakers(
                [item], [dict(row, speaker_name=nick)], {(None, None): {"小北"}}
            )
            self.assertEqual(item["narrative"], "我和" + expected + "聊到了小北。")
            self.assertEqual(item["subject"], "小北的画")
            self.assertEqual(item["claim"], "小北说画还没画完")
            self.assertIn("小北", item["tags"])

    def test_single_character_name_is_not_a_global_text_replacement(self):
        row = {
            "id": 23,
            "user_id": "u",
            "speaker_id": "u",
            "role": "user",
            "speaker_name": "海风",
            "content": "我明白了，白色的留白很好看。",
        }
        item = {
            "evidence_ids": [23],
            "kind": "summary",
            "subject": "白的画",
            "claim": "白说喜欢白色。",
            "narrative": "白问我，白天画的《白的海》好不好看。我才明白，白色也是一种留白。",
            "reason": "我记得白色的光，还有“白说过”的字样。",
            "tags": ["白", "留白", "白色"],
        }
        names = {(None, None): {"白"}}
        corrected = item.copy()
        bind_speakers([corrected], [row], names)
        self.assertEqual(corrected["subject"], "海风的画")
        self.assertEqual(corrected["claim"], "海风说喜欢白色。")
        self.assertEqual(
            corrected["narrative"],
            "海风问我，白天画的《白的海》好不好看。我才明白，白色也是一种留白。",
        )
        self.assertEqual(corrected["reason"], item["reason"])
        self.assertEqual(corrected["tags"], ["海风", "留白", "白色"])
        for evidence in ("我看见白在画画。", "我问白，画好了吗？", "我找过@白。"):
            actual = item.copy()
            bind_speakers([actual], [dict(row, content=evidence)], names)
            self.assertEqual(actual, item)
        original = item.copy()
        bind_speakers([original], [dict(row, speaker_name="白桦")], names)
        self.assertEqual(original, item)
