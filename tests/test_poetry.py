"""
tests/test_poetry.py - Offline Unit & Routing Tests for Khmer Master Poetry Engine
Covers all live failure cases reported on `ai-agent` (backtick-wrapped commands,
`/poems`, `/poemlist`, `/poemdiag`, `kakakati`, `peak_bram_bei`, rhythm spacing,
anti-chat/spelling/anachronism guards, 1-Tap Copy `<pre>` callback, and Quote HTML).
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import bot_core
import feature_router
import pc_queue_adapter as pqa
import poetry_engine as pe


def _make_test_bot():
    bot = bot_core.TelegramBot(token="test_poetry_tok")
    sent = []
    answers = []
    solver_calls = []

    bot.send_message = lambda *a, **kw: sent.append((
        a[0] if a else kw.get("chat_id"),
        a[1] if len(a) > 1 else kw.get("text", ""),
        kw,
    )) or {"message_id": 100 + len(sent)}
    bot.answer_callback_query = lambda cq_id, **kw: answers.append((cq_id, kw)) or True
    bot.send_chat_action = lambda *a, **k: True
    bot.solver.solve = lambda **kw: solver_calls.append(kw) or (True, "CHAT_LLM_SHOULD_NOT_RUN")
    return bot, sent, answers, solver_calls


def _dispatch_text(bot, text: str, chat_id: int = 555001, user_id: int = 555001, msg_id: int = 10):
    msg = {
        "message_id": msg_id,
        "chat": {"id": chat_id, "type": "private"},
        "from": {"id": user_id, "first_name": "Tester"},
        "text": text,
    }
    bot._dispatch_message_update(
        message=msg,
        chat_id=chat_id,
        message_id=msg_id,
        text=text,
        photo=None,
        document=None,
        voice=None,
        audio=None,
        caption="",
        reply_to_msg={},
        replied_photo=None,
        first_name="Tester",
        tg_lang_code="km",
        username="tester",
        update_id=1000 + msg_id,
    )


class TestPoetryRoutingAndQuality(unittest.TestCase):
    def setUp(self):
        pqa.reset_memory_store()
        with pe._POEM_CACHE_LOCK:
            pe._POEM_CACHE_MEM.clear()

    def test_clean_incoming_text_wrappers(self):
        self.assertEqual(pe.clean_incoming_text("`/poems`"), "/poems")
        self.assertEqual(pe.clean_incoming_text("```/poems```"), "/poems")
        self.assertEqual(pe.clean_incoming_text("```text\n/poemdiag\n```"), "/poemdiag")
        self.assertEqual(pe.clean_incoming_text('"`តែងកំណាព្យបទកាកគតិ រឿងគុណម្ដាយ ២ វគ្គ`"'), "តែងកំណាព្យបទកាកគតិ រឿងគុណម្ដាយ ២ វគ្គ")
        self.assertEqual(pe.clean_incoming_text("«/poemlist»"), "/poemlist")
        # Inline backticks inside normal message must NOT be altered
        normal = "សូមពន្យល់ `x = 1` នេះបន្តិច"
        self.assertEqual(pe.clean_incoming_text(normal), normal)

    def test_backtick_poems_command_never_hits_chat_llm(self):
        bot, sent, _answers, solver_calls = _make_test_bot()
        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false", "PC_QUEUE_BACKEND": "memory"}):
            _dispatch_text(bot, "`/poems`", msg_id=1)
        self.assertEqual(solver_calls, [])
        self.assertEqual(len(sent), 1)
        _cid, body, kw = sent[0]
        self.assertEqual(kw.get("parse_mode"), "HTML")
        self.assertIn("<blockquote>", body)
        self.assertIn("</blockquote>", body)
        self.assertIn("បទកាកគតិ", body)
        self.assertIn("បទពាក្យ ៩", body)

    def test_backtick_kakakati_mother_routes_and_quotes(self):
        bot, sent, _answers, solver_calls = _make_test_bot()
        kak_poem = pe.POETRY_METERS["kakakati"]["exemplar"]
        seen_args = []

        def _fake_llm(sp, up, temperature=0.5):
            seen_args.append((sp, up, temperature))
            return True, json.dumps({"title": "គុណម្ដាយ", "poem": kak_poem}, ensure_ascii=False), ""

        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false", "PC_QUEUE_BACKEND": "memory"}), \
             patch("poetry_engine._call_gemini_text_once", side_effect=_fake_llm):
            _dispatch_text(bot, "`តែងកំណាព្យបទកាកគតិ រឿងគុណម្ដាយ ២ វគ្គ`", msg_id=2)

        self.assertEqual(solver_calls, [])
        self.assertGreaterEqual(len(seen_args), 1)
        self.assertIn("បទកាកគតិ", seen_args[0][0])
        self.assertIn("២ វគ្គ".replace("២", "2"), seen_args[0][1])

        self.assertEqual(len(sent), 1)
        _cid, body, kw = sent[0]
        self.assertEqual(kw.get("parse_mode"), "HTML")
        self.assertIn("<b>គុណម្ដាយ (បទកាកគតិ)</b>", body)
        self.assertIn("<blockquote>", body)
        self.assertIn("</blockquote>", body)
        self.assertNotIn("|", body)
        self.assertNotIn("?", body)
        # Extract poem body inside <blockquote> and verify 2 stanzas x 7 lines x 4 syllables
        inner = body.split("<blockquote>", 1)[1].split("</blockquote>", 1)[0]
        stanzas = pe.parse_poem_stanzas(inner)
        self.assertEqual(len(stanzas), 2)
        for st in stanzas:
            self.assertEqual(len(st), 7)
            for ln in st:
                self.assertEqual(pe.count_khmer_syllables(ln), 4)
        # Inline buttons include 1-Tap Copy & callback_data <= 64 bytes
        kb = kw["reply_markup"]["inline_keyboard"]
        all_btns = [b for row in kb for b in row]
        copy_btn = next(b for b in all_btns if "ចម្លង 1-Tap" in b["text"])
        for b in all_btns:
            self.assertLessEqual(len(b["callback_data"].encode("utf-8")), 64)
        # Trigger 1-Tap Copy callback -> returns <pre> block
        self.assertTrue(feature_router.dispatch_callback(bot, "cq_cp", copy_btn["callback_data"], {}, 555001, 20))
        self.assertIn("<pre>", sent[-1][1])
        self.assertEqual(sent[-1][2].get("parse_mode"), "HTML")

    def test_backtick_peak_bram_bei_farm_rhythm_spacing(self):
        bot, sent, _answers, solver_calls = _make_test_bot()
        raw_unspaced = (
            "ពេលសិក្សាផ្ចិតផ្ចង់ត្រងត្រាប់ស្ដាប់\n"
            "តាមក្បួនច្បាប់គ្រូប្រាប់ត្រិះរិះគិត\n"
            "ខំសន្សំចំណេះចេះពិនិត្យ\n"
            "ជួយជីវិតលូតលាស់ឱ្យភ្លឺស្វាង ។\n\n"
            "ស្វែងបញ្ញាថ្លៃថ្លាព្យាយាមប្រឹង\n"
            "ឈ្វេងយល់ដឹងថ្លឹងថ្លែងជាសំអាង\n"
            "ដើរលើផ្លូវត្រឹមត្រូវដ៏ស្រឡាង\n"
            "រួមកសាងទឹកដីឱ្យល្បីល្បាញ ។"
        )
        seen_prompts = []

        def _fake_llm(sp, up, temperature=0.5):
            seen_prompts.append((sp, up))
            return True, json.dumps({"title": "រដូវច្រូតកាត់", "poem": raw_unspaced}, ensure_ascii=False), ""

        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false", "PC_QUEUE_BACKEND": "memory"}), \
             patch("poetry_engine._call_gemini_text_once", side_effect=_fake_llm):
            _dispatch_text(bot, "`តែងកំណាព្យបទពាក្យ ៨ រឿងស្រុកស្រែនារដូវច្រូតកាត់ ២ វគ្គ`", msg_id=3)

        self.assertEqual(solver_calls, [])
        self.assertIn("បទពាក្យ ៨", seen_prompts[0][0])
        self.assertIn("3-2-3", seen_prompts[0][0])
        _cid, body, kw = sent[0]
        self.assertEqual(kw.get("parse_mode"), "HTML")
        self.assertIn("<blockquote>", body)
        self.assertNotIn("?", body)
        self.assertNotIn("|", body)
        # Verify 3-2-3 spacing applied on lines
        first_line = body.split("<blockquote>", 1)[1].splitlines()[0]
        groups = first_line.split()
        self.assertEqual(len(groups), 3)
        self.assertEqual([pe.count_khmer_syllables(g) for g in groups], [3, 2, 3])

    def test_poemdiag_safe_no_secrets(self):
        bot, sent, _answers, solver_calls = _make_test_bot()
        with patch.dict(os.environ, {
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "GEMINI_API_KEY": "AIzaSECRET_MUST_NOT_LEAK_99999",
            "TELEGRAM_BOT_TOKEN": "123456:AASECRET_TOKEN",
            "VERCEL_GIT_COMMIT_SHA": "abcdef1234567890",
        }):
            _dispatch_text(bot, "`/poemdiag`", msg_id=4)
        self.assertEqual(solver_calls, [])
        _cid, body, kw = sent[0]
        self.assertEqual(kw.get("parse_mode"), "HTML")
        self.assertIn("poetry_engine=active", body)
        self.assertIn("meters=10", body)
        self.assertIn("commit=abcdef1", body)
        self.assertNotIn("AIzaSECRET", body)
        self.assertNotIn("AASECRET_TOKEN", body)

    def test_validator_blocks_chat_questions_typos_and_anachronisms(self):
        bad_poem = [
            [
                "ព័ត៌លឿងទុំ ពេញវាលខ្សាច់",
                "ផ្ជាប់ផ្ជាប់ កណ្ដាល ថ្ងៃរះ",
                "តើបងធ្លាប់ស្គាល់ភាពហត់នេះទេ?",
                "សូមឆ្លើយមកខ្ញុំ ។",
            ]
        ]
        val = pe.validate_poem(bad_poem, "peak_bram_bei", topic="ស្រុកស្រែនារដូវច្រូតកាត់")
        self.assertFalse(val["ok"])
        self.assertTrue(val["has_chat_question"])
        joined = " | ".join(val["errors"])
        self.assertIn("?", joined)
        self.assertIn("ព័ត៌", joined)
        self.assertIn("ផ្ជាប់ផ្ជាប់", joined)
        self.assertIn("វាលខ្សាច់", joined)

    def test_bare_meter_trigger_and_non_collision(self):
        self.assertTrue(pe.is_natural_poetry_trigger("បទកាកគតិ រឿងគុណម្ដាយ ២ វគ្គ"))
        self.assertFalse(pe.is_natural_poetry_trigger("តែងសេចក្ដីអំពីការសិក្សា"))
        self.assertFalse(pe.is_natural_poetry_trigger("តើអាចតែងកំណាព្យបានអត់?"))
        self.assertFalse(pe.is_natural_poetry_trigger("តើបទពាក្យ ៧ មានប៉ុន្មានព្យាង្គ?"))

    def test_locked_user_backtick_command_still_gated(self):
        bot, sent, _answers, solver_calls = _make_test_bot()
        with patch.dict(os.environ, {
            "BOT_ACCESS_LOCK_ENABLED": "true",
            "PC_OWNER_TELEGRAM_ID": "999999",
            "PC_QUEUE_BACKEND": "memory",
        }):
            _dispatch_text(bot, "`/poems`", chat_id=12345, user_id=12345, msg_id=9)
        self.assertEqual(solver_calls, [])
        self.assertTrue(sent)


if __name__ == "__main__":
    unittest.main(verbosity=2)
