import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from test_integration import Event, candidate
from test_logic import FakeNightContext, PerspectiveMemoryPlugin
from test_memories import record

from astrbot_plugin_perspective_memory import main
from astrbot_plugin_perspective_memory.reflection import voice
from astrbot_plugin_perspective_memory.recall import portable_view


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_day_night_versions_and_injection(self):
        event = Event(text="我喜欢《月夜》里那盏灯，暖暖的。")
        event.reply("我最喜欢《月夜》里的月光和留白。")
        fact = "对方喜欢《月夜》里的灯。"
        note = "他喜欢《月夜》里那盏灯，我竟先留意到他连着用了两个暖字。"
        diary = "今晚聊到《月夜》，我想多看看月光，他偏爱那盏灯。"
        mine = "我偏爱《月夜》的留白，月光在那儿才自在。"
        other = "我听他夸那盏灯暖暖的。看来《月夜》里抓住他的是灯光。"

        def respond(prompt):
            user, bot = json.loads(prompt)["episodes"]
            self.assertEqual(bot["speaker_name"], "我")
            self.assertIn("第一人称", ctx.system_prompt)
            self.assertIn("我的人格设定", ctx.system_prompt)
            self.assertIn("人格专用标记", ctx.system_prompt)
            if ctx.calls == 1:
                self.assertIn("普通记忆的写法", ctx.system_prompt)
                self.assertIn("不能只是把 claim 改写一遍", ctx.system_prompt)
                return json.dumps({"memories": [
                    record(user, kind="preference", subject="《月夜》", slot="", tags=["灯"],
                           claim=fact, narrative=note),
                    record(user, kind="summary", subject="《月夜》", slot="", tags=["月光"],
                           claim="讨论画里的灯和月光", narrative=diary, evidence_ids=[user["id"], bot["id"]]),
                ]})
            return json.dumps({"updates": [
                candidate(user, subject="《月夜》", claim=fact, narrative=other, quote="那盏灯"),
                candidate(bot, True, subject="《月夜》", claim="喜欢画里的留白", narrative=mine, quote="月光和留白"),
            ]})

        ctx = FakeNightContext(respond)
        ctx.persona_manager = SimpleNamespace(personas_v3=[{"name":"香夜梨", "prompt":"人格专用标记"}])
        ctx.register_web_api = lambda *_: None
        with tempfile.TemporaryDirectory() as directory, patch.object(
            main.StarTools, "get_data_dir", return_value=directory
        ):
            plugin = PerspectiveMemoryPlugin(ctx)
            store = plugin.store
            try:
                await plugin.after_message_sent(event)
                day = await plugin.run_memories()
                self.assertTrue(day["ok"], day)
                self.assertFalse(store.opinions())
                self.assertEqual({m["narrative"] for m in store.listing()[0]}, {note, diary})
                night = await plugin.run_nightly()
                self.assertTrue(night["ok"], night)
                self.assertEqual(ctx.calls, 2)
                self.assertEqual({o["narrative"] for o in store.opinions()}, {mine, other})
                cue = await plugin.compose_context(query="月夜", session_context=event.session())
                for t in (note, mine, other, fact):
                    self.assertIn(t, cue)
                self.assertNotIn(diary, cue)
                m = store.listing(q="连着")[0][0]
                self.assertEqual(m["claim"], fact)
                edited = store.change_memory(m["id"], m["updated_at"], {"narrative": "我记得那盏灯。"})
                snap = store.memory_history(m["id"])[0]
                self.assertEqual(snap["snapshot"]["narrative"], note)
                prior = store.change_memory(m["id"], edited["updated_at"], {}, snap["id"])
                self.assertEqual(prior["narrative"], note)
                original = store.opinions()[0]
                store.save_manual({**original, "narrative":"我换个说法。"})
                store.restore(original["id"], store.versions(original["id"])[0]["id"])
                self.assertEqual(store.opinion(original["id"])["narrative"], original["narrative"])
            finally:
                await plugin.terminate()

    def test_refuse_copied_first_person_and_new_numbers(self):
        sources = [{"role":"user", "content":"我喜欢海风"}]
        for bad in ("我喜欢海风", "她说“我喜欢海风”", "我知道他买了42本书", "用户画像：他告诉我。"):
            self.assertNotEqual(voice({"narrative":bad},"对方喜欢海风","preference",sources), bad)
        guess = voice({"narrative":"我确定他爱海风"},"对方喜欢海风","other_view",sources,"inferred")
        self.assertIn("猜", guess)
        self.assertFalse(portable_view({"subject":"海风", "claim":"空气清新", "narrative":"我记得她的私聊", "evidence_mode":"self_reflection"}))
