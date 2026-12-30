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
    edited = []
    answers = []
    solver_calls = []

    bot.send_message = lambda *a, **kw: sent.append((
        a[0] if a else kw.get("chat_id"),
        a[1] if len(a) > 1 else kw.get("text", ""),
        kw,
    )) or {"message_id": 100 + len(sent)}
    bot.edit_message_text = lambda *a, **kw: edited.append((
        a[0] if a else kw.get("chat_id"),
        a[1] if len(a) > 1 else kw.get("message_id"),
        a[2] if len(a) > 2 else kw.get("text", ""),
        kw,
    )) or True
    bot.answer_callback_query = lambda cq_id, **kw: answers.append((cq_id, kw)) or True
    bot.send_chat_action = lambda *a, **k: True
    bot.solver.solve = lambda **kw: solver_calls.append(kw) or (True, "CHAT_LLM_SHOULD_NOT_RUN")
    # Attach helper view of latest rendered message (edited if present, else last sent)
    bot._last_poem_msg = lambda: (edited[-1][0], edited[-1][2], edited[-1][3]) if edited else sent[-1]
    bot._edited = edited
    return bot, sent, answers, solver_calls


def _dispatch_text(bot, text: str, chat_id: int = 555001, user_id: int = 555001, msg_id: int = 10, reply_to_msg=None):
    rt = reply_to_msg or {}
    msg = {
        "message_id": msg_id,
        "chat": {"id": chat_id, "type": "private"},
        "from": {"id": user_id, "first_name": "Tester"},
        "text": text,
    }
    if rt:
        msg["reply_to_message"] = rt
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
        reply_to_msg=rt,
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
        self.assertIn("2 វគ្គ", seen_args[0][1])

        # Status waiting message sent immediately, then edited in place with final Quote poem!
        self.assertIn("⏳ កំពុងតែង", sent[0][1])
        _cid, body, kw = bot._last_poem_msg()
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
        _cid, body, kw = bot._last_poem_msg()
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

    def test_bad_poems_229_231_rejected_and_score_clamped(self):
        # Bad poem 1 (2:29 PM): nonsense/forced phrases (`ពរពោះពាស`, `ចិត្តល្អឥតអរ`)
        bad1 = [[
            "ម្ដាយពរពោះពាស",
            "ចិត្តល្អឥតអរ",
            "ការពារកូនចេះ",
            "បីបមបបោរ",
            "រក្សាចិត្តចង់",
            "ក្រែងក្រឡាស់រឿង",
            "ផ្ទាល់ដៃមិនណាយ ។",
        ]]
        v1 = pe.validate_poem(bad1, "kakakati", topic="គុណម្ដាយ")
        s1 = pe.score_poetic_craft(bad1, "kakakati", topic="គុណម្ដាយ")
        self.assertFalse(v1["ok"])
        self.assertGreater(len(v1["nonsense_errors"]), 0)
        self.assertGreaterEqual(s1["total_score"], 0.0)
        self.assertLess(s1["total_score"], 60.0)

        # Bad poem 2 (2:31 PM): 8 lines/stanza instead of 7 + broken rhymes
        bad2 = [
            ["កូនខំសិក្សា"] * 8,
            ["ចិត្តម៉ែល្អណាស់"] * 8,
        ]
        v2 = pe.validate_poem(bad2, "kakakati", topic="គុណម្ដាយ")
        s2 = pe.score_poetic_craft(bad2, "kakakati", topic="គុណម្ដាយ")
        self.assertFalse(v2["ok"])
        self.assertEqual(len(v2["line_count_errors"]), 2)
        self.assertTrue(any("line_count_mismatch" in e for e in v2["line_count_errors"]))
        self.assertGreaterEqual(s2["total_score"], 0.0)
        self.assertLess(s2["total_score"], 60.0)

    def test_good_kakakati_mother_benchmark_and_clean_quote_output(self):
        st = pe.parse_poem_stanzas(pe.KAKAKATI_MOTHER_BENCHMARK)
        v = pe.validate_poem(st, "kakakati", topic="គុណម្ដាយ")
        sc = pe.score_poetic_craft(st, "kakakati", topic="គុណម្ដាយ")
        self.assertTrue(v["ok"], f"Benchmark failed: {v}")
        self.assertEqual(len(st), 2)
        self.assertEqual([len(s) for s in st], [7, 7])
        self.assertGreaterEqual(sc["total_score"], 0.0)
        self.assertLessEqual(sc["total_score"], 100.0)

        # Verify clean Telegram Quote output (14 vertical lines, NO quality footer, NO `|`)
        bot, sent, _answers, _sc = _make_test_bot()
        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false", "PC_QUEUE_BACKEND": "memory"}), \
             patch("poetry_engine._call_gemini_text_once", return_value=(
                 True,
                 json.dumps({
                     "title": "គុណម្ដាយ",
                     "stanza_ideas": ["ម្ដាយពពោះថែរក្សាកូន", "កូនចងចាំតបគុណ"],
                     "stanzas": st,
                 }, ensure_ascii=False),
                 "",
             )):
            _dispatch_text(bot, "`តែងកំណាព្យបទកាកគតិ រឿងគុណម្ដាយ ២ វគ្គ`", msg_id=12)
        _cid, body, kw = bot._last_poem_msg()
        self.assertEqual(kw.get("parse_mode"), "HTML")
        self.assertNotIn("ពិន្ទុគុណភាព៖", body)
        self.assertNotIn("|", body)
        inner = body.split("<blockquote>", 1)[1].split("</blockquote>", 1)[0]
        poem_lines = [ln for ln in inner.splitlines() if ln.strip()]
        self.assertEqual(len(poem_lines), 14)
        self.assertTrue(poem_lines[6].endswith(" ។"))
        self.assertTrue(poem_lines[13].endswith(" ។"))

    def test_semantic_critic_triggers_repair_even_when_rhymes_pass(self):
        good_st = pe.parse_poem_stanzas(pe.KAKAKATI_MOTHER_BENCHMARK)
        draft_calls = []
        critic_calls = []

        def _fake_llm(sp, up, temperature=0.48):
            draft_calls.append((up, temperature))
            return True, json.dumps({"title": "គុណម្ដាយ", "stanzas": good_st}, ensure_ascii=False), ""

        def _fake_critic(stanzas, topic, meter_key):
            critic_calls.append(len(critic_calls) + 1)
            if len(critic_calls) == 1:
                return {
                    "meaning_score": 62.0,
                    "naturalness_score": 65.0,
                    "bad_phrases": [{"line": "ពពោះខំថែ", "phrase": "តេស្ត", "reason": "needs richer emotion"}],
                    "verdict": "revise",
                    "evaluated": True,
                }
            return {
                "meaning_score": 92.0,
                "naturalness_score": 94.0,
                "bad_phrases": [],
                "verdict": "pass",
                "evaluated": True,
            }

        res = pe.generate_poem(
            "kakakati",
            topic="គុណម្ដាយ",
            num_stanzas=2,
            n_drafts=1,
            llm_fn=_fake_llm,
            critic_fn=_fake_critic,
            max_repairs=2,
        )
        self.assertTrue(res["ok"])
        # Critic ran before AND after repair -> triggered 1 targeted repair round!
        self.assertEqual(len(critic_calls), 2)
        self.assertEqual(len(draft_calls), 2)
        self.assertGreaterEqual(draft_calls[1][1], 0.25)
        self.assertLessEqual(draft_calls[1][1], 0.35)
        self.assertGreaterEqual(res["score"]["total_score"], 0.0)
        self.assertLessEqual(res["score"]["total_score"], 100.0)

    def test_three_live_inputs_clean_forcereply_and_zero_silent_failures(self):
        kak_st = pe.parse_poem_stanzas(pe.KAKAKATI_MOTHER_BENCHMARK)
        with pe._PENDING_METER_LOCK:
            pe._PENDING_METER_MEM.clear()

        # Case A: Callback `poem:pick:kakakati` sends clean prompt (NO `[meter:...]`, uses `<i>`)
        bot, sent, _ans, _sc = _make_test_bot()
        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false", "PC_QUEUE_BACKEND": "memory"}):
            self.assertTrue(feature_router.dispatch_callback(bot, "cq_pick", "poem:pick:kakakati", {}, 555001, 1))
        prompt_txt = sent[-1][1]
        self.assertNotIn("[meter:", prompt_txt)
        self.assertIn("<i>", prompt_txt)
        self.assertNotIn("<code>", prompt_txt)
        rt_clean = {"text": prompt_txt}

        # Case B: Reply `"ការសិក្សា"` -> uses pending `kakakati`, instant status -> edited Quote
        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false", "PC_QUEUE_BACKEND": "memory"}), \
             patch("poetry_engine._call_gemini_text_once", return_value=(
                 True, json.dumps({"title": "ពន្លឺការសិក្សា", "stanzas": pe.parse_poem_stanzas(pe.POETRY_METERS["kakakati"]["exemplar"])}, ensure_ascii=False), ""
             )):
            _dispatch_text(bot, "ការសិក្សា", msg_id=20, reply_to_msg=rt_clean)
        _cid, body_b, kw_b = bot._last_poem_msg()
        self.assertEqual(kw_b.get("parse_mode"), "HTML")
        self.assertIn("បទកាកគតិ", body_b)
        self.assertIn("<blockquote>", body_b)
        self.assertNotIn("ពិន្ទុគុណភាព", body_b)
        self.assertNotIn("[meter:", body_b)

        # Case C: Reply full sentence `"តែងកំណាព្យបទកាកគតិ រឿងគុណម្ដាយ ២ វគ្គ"` -> extracts topic cleanly
        seen_up = []
        def _cap_llm(sp, up, temperature=0.48):
            seen_up.append(up)
            return True, json.dumps({"title": "គុណម្ដាយ", "stanzas": kak_st}, ensure_ascii=False), ""
        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false", "PC_QUEUE_BACKEND": "memory"}), \
             patch("poetry_engine._call_gemini_text_once", side_effect=_cap_llm):
            _dispatch_text(bot, "តែងកំណាព្យបទកាកគតិ រឿងគុណម្ដាយ ២ វគ្គ", msg_id=21, reply_to_msg=rt_clean)
        self.assertIn("«គុណម្ដាយ»", seen_up[0])
        self.assertNotIn("តែងកំណាព្យបទ", seen_up[0].split("ប្រធានបទ៖", 1)[1].split("\n", 1)[0])

        # Case D: Simulated exception in generate_poem -> NEVER silent! User gets clear error message
        bot_err, sent_err, _a, _s = _make_test_bot()
        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false", "PC_QUEUE_BACKEND": "memory"}), \
             patch("poetry_engine.generate_poem", side_effect=TimeoutError("simulated timeout")):
            _dispatch_text(bot_err, "តែងកំណាព្យបទកាកគតិ រឿងគុណម្ដាយ ២ វគ្គ", msg_id=22)
        self.assertIn("⏳ កំពុងតែង", sent_err[0][1])
        self.assertIn("TimeoutError", bot_err._last_poem_msg()[1])

        # Case E: Call 2 timeout -> ALWAYS returns Call 1 poem, total calls <= 2!
        call_n = []
        def _call2_timeout(sp, up, temperature=0.48):
            call_n.append(1)
            if len(call_n) == 1:
                # Imperfect draft triggers Call 2 polish
                return True, json.dumps({"title": "គុណម្ដាយ", "stanzas": [["ម្ដាយថ្នមបីប្រាណ"] * 7]}, ensure_ascii=False), ""
            raise TimeoutError("call 2 timeout")
        res_fb = pe.generate_poem("kakakati", topic="គុណម្ដាយ", num_stanzas=1, n_drafts=1, max_repairs=1, llm_fn=_call2_timeout)
        self.assertTrue(res_fb["ok"])
        self.assertLessEqual(res_fb["llm_calls"], 2)

    def test_429_model_fallback_and_single_call_quota_saver(self):
        import gemini_key_manager as gkm
        gkm.clear_key_cooldowns()
        kak_st = pe.parse_poem_stanzas(pe.KAKAKATI_MOTHER_BENCHMARK)
        hit_urls = []

        class _MockResp:
            def __init__(self, code, payload_obj=None, text=""):
                self.status_code = code
                self._obj = payload_obj or {}
                self.text = text
            def json(self):
                return self._obj

        def _mock_post(url, **kw):
            hit_urls.append(url)
            if "gemini-2.5-pro:" in url or "gemini-2.5-flash:" in url:
                return _MockResp(429, text='{"error":{"message":"Quota exceeded PerMinute"}}')
            return _MockResp(200, payload_obj={
                "candidates": [{"content": {"parts": [{"text": json.dumps({"title": "គុណម្ដាយ", "stanzas": kak_st}, ensure_ascii=False)}]}}],
            })

        # 1) pro & flash return 429 -> automatically falls back to `gemini-2.5-flash-lite` & succeeds!
        with patch.dict(os.environ, {"POETRY_MODELS": "", "POETRY_CRITIC_LLM": "false", "GEMINI_API_KEYS": "AIzaKeyTestA111111,AIzaKeyTestB222222"}), \
             patch("http_client.http_post", side_effect=_mock_post):
            res = pe.generate_poem("kakakati", topic="គុណម្ដាយ", num_stanzas=2)
        self.assertTrue(res["ok"])
        self.assertTrue(any("gemini-2.5-flash:" in u for u in hit_urls))
        self.assertTrue(any("gemini-2.5-flash-lite:" in u for u in hit_urls))
        # When Call 1 passes validate_poem() and POETRY_CRITIC_LLM=false -> strictly 1 logical LLM call!
        self.assertEqual(res["llm_calls"], 1)
        self.assertEqual(pe._LAST_DIAG_SCORE["last_model_used"], "gemini-2.5-flash-lite")

        # 2) Call 1 succeeds with minor error, Call 2 hits 429 -> STILL returns Call 1 poem!
        call_seq = []
        def _call2_429(sp, up, temperature=0.48):
            call_seq.append(1)
            if len(call_seq) == 1:
                return True, json.dumps({"title": "គុណម្ដាយ", "stanzas": [["ម្ដាយថ្នមបីប្រាណ"] * 7]}, ensure_ascii=False), ""
            return False, "", "gemini-2.5-flash:HTTP429_rpm"

        res_c2 = pe.generate_poem("kakakati", topic="គុណម្ដាយ", num_stanzas=1, n_drafts=1, max_repairs=1, llm_fn=_call2_429)
        self.assertTrue(res_c2["ok"])
        self.assertEqual(res_c2["title"], "គុណម្ដាយ")

        # 3) Distinct RPM vs Daily Quota Khmer error messages (ZERO key leak!)
        self.assertEqual(pe.classify_429_error("Quota exceeded PerMinute", "HTTP429"), "rpm")
        self.assertEqual(pe.classify_429_error("generate_requests_per_model_per_day limit: 0", "HTTP429"), "daily")
        rpm_msg = pe.format_poetry_error_message("gemini-2.5-flash:HTTP429_rpm", "rpm")
        day_msg = pe.format_poetry_error_message("gemini-2.5-flash:HTTP429_daily", "daily")
        self.assertIn("429 RPM", rpm_msg)
        self.assertIn("429 Daily Quota", day_msg)
        self.assertNotIn("AIzaKeyTest", rpm_msg + day_msg)

        # 4) /poemdiag displays keys_count, model_chain, critic_llm=off, ZERO secrets!
        bot, sent, _ans, _sc = _make_test_bot()
        with patch.dict(os.environ, {
            "BOT_ACCESS_LOCK_ENABLED": "false",
            "POETRY_CRITIC_LLM": "false",
            "GEMINI_API_KEY": "",
            "GEMINI_API_KEYS": "AIzaKeyTestA111111,AIzaKeyTestB222222",
        }):
            _dispatch_text(bot, "/poemdiag", msg_id=30)
        diag_body = sent[-1][1]
        self.assertIn("keys_count=2", diag_body)
        self.assertIn("model_chain=gemini-2.5-pro,gemini-2.5-flash", diag_body)
        self.assertIn("critic_llm=off", diag_body)
        self.assertNotIn("AIzaKeyTest", diag_body)

    def test_403_skip_dead_keys_and_poemdiag_check(self):
        import gemini_key_manager as gkm
        gkm.clear_key_cooldowns()
        kak_st = pe.parse_poem_stanzas(pe.KAKAKATI_MOTHER_BENCHMARK)

        # 1) GEMINI_API_KEYS parsing with spaces, quotes, newlines & trailing commas
        self.assertEqual(gkm._parse_key_tokens(' "k1", k2 , \n'), ["k1", "k2"])

        class _R:
            def __init__(self, code, obj=None, text=""):
                self.status_code = code
                self._obj = obj or {}
                self.text = text
            def json(self):
                return self._obj

        # 2) key#1 -> 403 leaked, key#2 -> 200 OK => skips key#1 & succeeds via key#2!
        seen_keys_1 = []
        def _post_case1(url, **kw):
            k = (kw.get("headers") or {}).get("x-goog-api-key", "")
            seen_keys_1.append(k)
            if k == "AIzaDeadLeakedKey111111":
                return _R(403, text='{"error":{"status":"PERMISSION_DENIED","message":"Your API key was reported as leaked."}}')
            return _R(200, obj={"candidates": [{"content": {"parts": [{"text": json.dumps({"title": "គុណម្ដាយ", "stanzas": kak_st}, ensure_ascii=False)}]}}]})

        with patch.dict(os.environ, {"POETRY_CRITIC_LLM": "false", "GEMINI_API_KEY": "", "GEMINI_API_KEYS": '"AIzaDeadLeakedKey111111", AIzaGoodKey222222 , \n'}), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaDeadLeakedKey111111", "AIzaGoodKey222222"]), \
             patch("http_client.http_post", side_effect=_post_case1):
            r1 = pe.generate_poem("kakakati", topic="គុណម្ដាយ", num_stanzas=2)
        self.assertTrue(r1["ok"])
        self.assertTrue(gkm.is_key_in_cooldown("AIzaDeadLeakedKey111111"))

        # 3) key#1 -> 403 api_disabled, key#2 -> 429 RPM, key#3 -> 200 OK
        gkm.clear_key_cooldowns()
        def _post_case2(url, **kw):
            k = (kw.get("headers") or {}).get("x-goog-api-key", "")
            if k == "AIzaDisabledKey111111":
                return _R(403, text='{"error":{"status":"PERMISSION_DENIED","message":"Generative Language API has not been used in project or it is disabled."}}')
            if k == "AIzaRateLimitKey222222":
                return _R(429, text='{"error":{"message":"Quota exceeded PerMinute"}}')
            return _R(200, obj={"candidates": [{"content": {"parts": [{"text": json.dumps({"title": "គុណម្ដាយ", "stanzas": kak_st}, ensure_ascii=False)}]}}]})

        with patch.dict(os.environ, {"POETRY_CRITIC_LLM": "false", "GEMINI_API_KEY": "", "GEMINI_API_KEYS": "AIzaDisabledKey111111,AIzaRateLimitKey222222,AIzaHealthyKey333333"}), \
             patch("gemini_key_manager.get_ordered_keys", return_value=["AIzaDisabledKey111111", "AIzaRateLimitKey222222", "AIzaHealthyKey333333"]), \
             patch("http_client.http_post", side_effect=_post_case2):
            r2 = pe.generate_poem("kakakati", topic="គុណម្ដាយ", num_stanzas=2)
        self.assertTrue(r2["ok"])
        self.assertTrue(gkm.is_key_in_cooldown("AIzaDisabledKey111111"))

        # 4) All keys -> 403 leaked => clear Khmer message mentioning `403 leaked`, ZERO raw keys!
        gkm.clear_key_cooldowns()
        def _post_all_leaked(url, **kw):
            return _R(403, text='{"error":{"status":"PERMISSION_DENIED","message":"Your API key was reported as leaked."}}')

        bot, sent, _ans, _sc = _make_test_bot()
        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false", "POETRY_CRITIC_LLM": "false", "GEMINI_API_KEY": "", "GEMINI_API_KEYS": "AIzaSecretLeakA999999,AIzaSecretLeakB888888"}), \
             patch("http_client.http_post", side_effect=_post_all_leaked):
            _dispatch_text(bot, "តែងកំណាព្យបទកាកគតិ រឿងគុណម្ដាយ ២ វគ្គ", msg_id=40)
        err_out = bot._last_poem_msg()[1]
        self.assertIn("403 leaked", err_out)
        self.assertNotIn("AIzaSecretLeak", err_out)

        # 5) /poemdiag check probes key#1..key#3 with ZERO key characters leaked!
        def _get_probe(url, **kw):
            k = (kw.get("headers") or {}).get("x-goog-api-key", "")
            if k == "AIzaProbeOk111111":
                return _R(200)
            if k == "AIzaProbeLeak222222":
                return _R(403, text='{"error":{"message":"API key was reported as leaked."}}')
            return _R(403, text='{"error":{"message":"API has not been used or is disabled."}}')

        bot2, sent2, _a2, _s2 = _make_test_bot()
        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false", "GEMINI_API_KEY": "", "GEMINI_API_KEYS": "AIzaProbeOk111111,AIzaProbeLeak222222,AIzaProbeOff333333"}), \
             patch("http_client.http_get", side_effect=_get_probe):
            _dispatch_text(bot2, "/poemdiag check", msg_id=41)
        chk_out = sent2[-1][1]
        self.assertIn("key#1: OK", chk_out)
        self.assertIn("key#2: FAIL HTTP403 (leaked)", chk_out)
        self.assertIn("key#3: FAIL HTTP403 (api_disabled)", chk_out)
        self.assertNotIn("AIzaProbe", chk_out)

    def test_636pm_broken_poem_thinking_config_and_repair_pass(self):
        # 1) Exact bad poem from 6:36 PM (`image_b28936.png`)
        bad_lines = [
            "ម្ដាយថ្នមបីប្រាណ",
            "ចិត្តមេត្តាខាន",
            "កូនសោកាម្ដាយ",
            "រលាយទុក្ខភ័យ",
            "បីបមថែថ្លៃ",
            "កូនសុខសាន្តកាយ",
            "រាល់រាត្រីថ្ងៃ",
            "រាត្រីកន្លង",
            "កូនត្រូវឆ្លង",
            "សងគុណម្ដាយ",
            "ចិត្តកតញ្ញូ",
            "មិនឱ្យស្ដាយ",
            "រស់រាយកាយ",
            "រុងរឿងជ័យ",
        ]
        for short_ln in ("កូនត្រូវឆ្លង", "សងគុណម្ដាយ", "មិនឱ្យស្ដាយ", "រស់រាយកាយ", "រុងរឿងជ័យ"):
            self.assertEqual(pe.count_khmer_syllables(short_ln), 3, f"Expected 3 syllables for {short_ln}")
        for four_ln in ("ម្ដាយថ្នមបីប្រាណ", "រាត្រីកន្លង", "ចិត្តកតញ្ញូ", "ត្រិះរិះពិនិត្យ", "ខិតខំផ្ចង់គិត", "ជីវិតថ្លាថ្លៃ", "វិជ្ជាជួយប្រាណ", "នាំបានសុខសាន្ត", "ក្សេមក្សាន្តស្រស់ស្រាយ"):
            self.assertEqual(pe.count_khmer_syllables(four_ln), 4, f"Expected 4 syllables for {four_ln}")

        bad_st = [bad_lines[:7], bad_lines[7:]]
        v_bad = pe.validate_poem(bad_st, "kakakati", topic="គុណម្ដាយ", strict_register=True)
        self.assertFalse(v_bad["ok"])
        self.assertEqual(len(v_bad["syllable_errors"]), 5)
        self.assertTrue(any("«ថ្ងៃ»↔«ម្ដាយ»" in e for e in v_bad["cross_rhyme_errors"]), f"CROSS={v_bad['cross_rhyme_errors']}")
        self.assertTrue(any("«ម្ដាយ»" in e and "repeated_rhyme_word_across_stanzas" in e for e in v_bad["intra_rhyme_errors"]))
        self.assertTrue(any("«កាយ»" in e and "repeated_rhyme_word_across_stanzas" in e for e in v_bad["intra_rhyme_errors"]))
        self.assertTrue(any("«ខាន»" in e and "«សោ»" in e for e in v_bad["intra_rhyme_errors"]))
        self.assertTrue(any("«ម្ដាយ»" in e and "«ថ្លៃ»" in e for e in v_bad["intra_rhyme_errors"]))
        self.assertTrue(any("«ភ័យ»" in e and "«បម»" in e for e in v_bad["intra_rhyme_errors"]))
        self.assertTrue(any("«កាយ»" in e and "«រា»" in e for e in v_bad["intra_rhyme_errors"]))

        # 2) Good Kakakati exemplar (`វិជ្ជាជួយប្រាណ`) & benchmark (`ម្ដាយថ្នមបីប្រាណ`) pass strict_register=True!
        self.assertTrue(pe.validate_poem(pe.parse_poem_stanzas(pe.POETRY_METERS["kakakati"]["exemplar"]), "kakakati", strict_register=True)["ok"])
        self.assertTrue(pe.validate_poem(pe.parse_poem_stanzas(pe.KAKAKATI_MOTHER_BENCHMARK), "kakakati", strict_register=True)["ok"])

        # 3) Explicit `lines_syllables` JSON schema parser
        structured_json = json.dumps({
            "title": "គុណម្ដាយ",
            "story_plan": ["វគ្គ១៖ ...", "វគ្គ២៖ ..."],
            "literary_craft": {"attharup_imagery": ["ម្លប់"], "attharos_tone": "កតញ្ញូ"},
            "stanzas": [
                {"lines_syllables": [["ម្ដាយ", "ថ្នម", "បី", "ប្រាណ"], ["ឱ្យ", "កូន", "សុខ", "សាន្ត"]]},
            ],
        }, ensure_ascii=False)
        t_out, p_out = pe._extract_json_poem(structured_json)
        self.assertEqual(t_out, "គុណម្ដាយ")
        self.assertEqual(p_out, "ម្ដាយថ្នមបីប្រាណ\nឱ្យកូនសុខសាន្ត")

        # 4) Thinking model priority config: `gemini-2.5-pro (1024)` -> `gemini-2.5-flash (2048)` -> fallback no-thinking on 400/429
        posted = []
        class _R2:
            def __init__(self, code, obj=None):
                self.status_code = code
                self._obj = obj or {}
                self.text = ""
            def json(self):
                return self._obj

        def _mock_think_post(url, **kw):
            posted.append((url, kw.get("json", {}).get("generationConfig", {})))
            if "gemini-2.5-pro" in url:
                return _R2(429)
            return _R2(200, obj={"candidates": [{"content": {"parts": [{"text": structured_json}]}}]})

        with patch.dict(os.environ, {"POETRY_MODELS": "", "GEMINI_API_KEY": "", "GEMINI_API_KEYS": "AIzaThinkKey111111"}), \
             patch("http_client.http_post", side_effect=_mock_think_post):
            ok_t, _, _ = pe._call_gemini_text_once("sys", "usr", temperature=0.70)
        self.assertTrue(ok_t)
        self.assertEqual(posted[0][1].get("thinkingConfig"), {"thinkingBudget": 2048})
        self.assertEqual(posted[1][1].get("thinkingConfig"), {"thinkingBudget": 2048})
        self.assertNotIn("responseMimeType", posted[0][1])
        self.assertNotIn("responseMimeType", posted[1][1])
        self.assertGreaterEqual(posted[0][1].get("maxOutputTokens", 0), 4096)
        self.assertGreaterEqual(posted[1][1].get("maxOutputTokens", 0), 4096)
        self.assertEqual(pe._LAST_DIAG_SCORE["last_thinking_budget"], 2048)
        self.assertEqual(pe._LAST_DIAG_SCORE["last_fallback_trace"], "pro:429->flash:ok")

        # 5) Repair trigger test: Call 1 returns broken 6:36 PM poem -> Call 2 receives exact errors -> returns good poem!
        good_st = pe.parse_poem_stanzas(pe.KAKAKATI_MOTHER_BENCHMARK)
        seen_prompts = []
        def _repair_llm(sp, up, temperature=0.55):
            seen_prompts.append(up)
            if len(seen_prompts) == 1:
                return True, json.dumps({"title": "គុណម្ដាយ", "stanzas": bad_st}, ensure_ascii=False), ""
            return True, json.dumps({"title": "គុណម្ដាយ", "stanzas": good_st}, ensure_ascii=False), ""

        r_rep = pe.generate_poem("kakakati", topic="គុណម្ដាយ", num_stanzas=2, n_drafts=1, max_repairs=2, llm_fn=_repair_llm)
        self.assertTrue(r_rep["ok"])
        self.assertEqual(len(seen_prompts), 2)
        self.assertIn("«ថ្ងៃ»↔«ម្ដាយ»", seen_prompts[1])
        self.assertTrue(pe.validate_poem(r_rep["stanzas"], "kakakati", topic="គុណម្ដាយ")["ok"])

    def test_gemini_web_plaintext_mode_and_forced_doubling(self):
        # 1) Forced word doubling detector (`ថែថែ`, `ស្នងស្នង`, `ថ្ងៃថ្ងៃ`, `មាតាម្ដាយ`)
        bad_lines = [
            "ទឹកដោះថ្លាថ្លៃ",
            "ម៉ែខំថែថែ",
            "ប្រាជ្ញារុងរឿង",
            "ចាំគុណមាតាម្ដាយ",
            "ខំតបស្នងស្នង",
            "រាល់រាត្រីថ្ងៃថ្ងៃ",
            "ជីវិតសុខស្រាយ ។",
        ]
        dbl = pe.has_forced_word_doubling(bad_lines)
        for exp in ("ថែថែ", "ស្នងស្នង", "ថ្ងៃថ្ងៃ", "មាតាម្ដាយ"):
            self.assertIn(exp, dbl, f"Missing forced doubling {exp} in {dbl}")
        self.assertEqual(pe.count_khmer_syllables("ចាំគុណមាតាម្ដាយ"), 5)
        v_bad = pe.validate_poem([bad_lines], "kakakati", topic="គុណម្ដាយ")
        self.assertFalse(v_bad["ok"])
        self.assertTrue(any("forced_word_doubling" in e for e in v_bad["nonsense_errors"]))
        self.assertTrue(any("ឃ្លា4: 5 ព្យាង្គ" in e for e in v_bad["syllable_errors"]))
        self.assertGreater(len(v_bad["intra_rhyme_errors"]), 0)

        # Good Kakakati exemplar has ZERO forced doubling and passes validate_poem!
        good_ex = pe.parse_poem_stanzas(pe.POETRY_METERS["kakakati"]["exemplar"])
        self.assertEqual(pe.has_forced_word_doubling([ln for st in good_ex for ln in st]), [])
        self.assertTrue(pe.validate_poem(good_ex, "kakakati")["ok"])

        # 2) Plain-text `<title>` + `<poem>` parser (and fallback when tags omitted)
        raw_tagged = f"<title>គុណម្ដាយ (បទកាកគតិ)</title>\n<poem>\n{pe.KAKAKATI_MOTHER_BENCHMARK}\n</poem>"
        t1, p1 = pe._extract_json_poem(raw_tagged)
        self.assertEqual(t1, "គុណម្ដាយ")
        self.assertIn("ម្ដាយថ្នមបីប្រាណ", p1)
        self.assertNotIn("<poem>", p1)

        raw_plain = f"<title>វិជ្ជា</title>\n{pe.POETRY_METERS['kakakati']['exemplar']}"
        t2, p2 = pe._extract_json_poem(raw_plain)
        self.assertEqual(t2, "វិជ្ជា")
        self.assertIn("ត្រិះរិះពិនិត្យ", p2)

        # 3) Plain-text API call omits `responseMimeType` & uses `maxOutputTokens >= 4096` + updates /poemdiag
        posted_cfgs = []
        class _R3:
            status_code = 200
            text = ""
            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": raw_tagged}]}}]}

        bot, sent, _ans, _sc = _make_test_bot()
        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false", "POETRY_MODELS": "", "GEMINI_API_KEY": "", "GEMINI_API_KEYS": "AIzaWebKey111111"}), \
             patch("http_client.http_post", side_effect=lambda url, **kw: posted_cfgs.append(kw.get("json", {}).get("generationConfig", {})) or _R3()):
            _dispatch_text(bot, "តែងកំណាព្យបទកាកគតិ រឿងគុណម្ដាយ ២ វគ្គ", msg_id=60)
            _dispatch_text(bot, "/poemdiag", msg_id=61)
        self.assertGreaterEqual(len(posted_cfgs), 1)
        self.assertNotIn("responseMimeType", posted_cfgs[0])
        self.assertGreaterEqual(posted_cfgs[0].get("maxOutputTokens", 0), 4096)
        self.assertIn("<blockquote>", bot._edited[-1][2])
        diag = sent[-1][1]
        self.assertIn("last_model_used=gemini-2.5-pro", diag)
        self.assertIn("last_thinking_budget=2048", diag)
        self.assertIn("last_fallback_trace=pro:ok", diag)
        self.assertIn("last_validation_errors_count=0", diag)
        self.assertNotIn("AIzaWebKey", diag)

    def test_711pm_poem_all_6_errors_model_priority_4keys_and_poet_editor(self):
        import gemini_key_manager as gkm
        gkm.clear_key_cooldowns()

        # 1) Exact 7:11 PM poem (`image_b19c53.png`) MUST fail (`ok == False`) and catch ALL 6 errors!
        poem_711 = (
            "មាតាបីបម\n"
            "កាយកូនសុខសម\n"
            "ខំថ្នមចិត្តកាយ\n"
            "ពពោះផ្ចង់ថែ\n"
            "មេត្តាធំក្រៃ\n"
            "បំបៅរាល់ថ្ងៃ\n"
            "ផ្ទាល់ដៃមិនណាយ ។\n\n"
            "ថ្លៃថ្លាគុណម៉ែ\n"
            "កូនត្រូវទំនេរ\n"
            "រំលែកទុក្ខស្រាយ\n"
            "រៀនធ្វើជាកូន\n"
            "ចងចិត្តនឹកស្ដាយ\n"
            "តបស្នងរាយមាយ\n"
            "ស្រស់ស្រាយរុងរឿង ។"
        )
        # Verify `កាយកូនសុខសម` splits cleanly to 4 syllables (no false positive on 1.4 បម = 2.4 សម = 3.2 ថ្នម)
        self.assertEqual(pe.split_khmer_syllables("កាយកូនសុខសម"), ["កាយ", "កូន", "សុខ", "សម"])
        v_711 = pe.validate_poem("kakakati", poem_711)
        self.assertFalse(v_711["ok"])
        self.assertEqual(v_711["syllable_errors"], [], f"Unexpected syllable errors: {v_711['syllable_errors']}")
        all_errs = " | ".join(v_711["errors"])
        # Error 1: S1 `3.4 កាយ ≠ 5.4 ក្រៃ`
        self.assertIn("3.4«កាយ»↔5.4«ក្រៃ»", all_errs)
        # Error 2: S1 `4.4 ថែ ≠ 5.2 តា` (`មេត្តា`)
        self.assertIn("4.4«ថែ»↔5.2«តា»", all_errs)
        # Error 3: S2 `1.4 ម៉ែ ≠ 2.4 នេរ ≠ 3.2 លែក`
        self.assertIn("1.4«ម៉ែ»↔2.4«នេរ»", all_errs)
        self.assertIn("2.4«នេរ»↔3.2«លែក»", all_errs)
        # Error 4: S2 `4.4 កូន ≠ 5.2 ចិត្ត`
        self.assertIn("4.4«កូន»↔5.2«ចិត្ត»", all_errs)
        # Error 5: `6.4 មាយ [o] ≠ ណាយ/ស្រាយ/ស្ដាយ [a]` (`register_mismatch`)
        self.assertGreater(len(v_711["register_errors"]), 0)
        self.assertIn("register_mismatch", all_errs)
        self.assertIn("«ណាយ»[a]↔6.4«មាយ»[o]", all_errs)
        # Error 6: `ស្រាយ` duplicated twice in Stanza 2 (`3.4` & `7.2`) (`duplicate_rhyme_word_in_stanza`)
        self.assertGreater(len(v_711["duplicate_rhyme_errors"]), 0)
        self.assertIn("duplicate_rhyme_word_in_stanza", all_errs)
        self.assertIn("«ស្រាយ» (3.4↔7.2)", all_errs)

        # 2) Verified fixed poem (`មាតាបីបម ... ស្រស់ស្រាយរុងរឿង`) -> `ok == True`, 0 errors!
        good_poem = (
            "មាតាបីបម\n"
            "កាយកូនសុខសម\n"
            "ខំថ្នមចិត្តកាយ\n"
            "ពពោះខំថែ\n"
            "គុណម៉ែសុសសាយ\n"
            "អប់រំវែងឆ្ងាយ\n"
            "ប្រែក្លាយមិនណាយ ។\n\n"
            "កូនសូមចងចាំ\n"
            "គោរពពាក្យផ្ដាំ\n"
            "រាល់ឆ្នាំជូនម្ដាយ\n"
            "ខិតខំប្រឹងប្រែង\n"
            "ស្វះស្វែងត្រួសត្រាយ\n"
            "តបគុណមិនស្ដាយ\n"
            "ស្រស់ស្រាយរុងរឿង ។"
        )
        v_good = pe.validate_poem("kakakati", good_poem, topic="គុណម្ដាយ")
        self.assertTrue(v_good["ok"], f"Expected 0 errors on good_poem, got: {v_good}")
        self.assertEqual(v_good["errors"], [])

        # Verify ALL 10 meter exemplars and ALL curated rhyme families pass strict_register=True!
        for m_key, m_cfg in pe.POETRY_RULES.items():
            vm = pe.validate_poem(m_key, m_cfg["exemplar"])
            self.assertTrue(vm["ok"], f"Exemplar {m_key} failed strict validation: {vm}")
        for fam in pe.CURATED_RHYME_FAMILIES:
            h = fam["words"][0]
            for w in fam["words"][1:]:
                self.assertTrue(pe.rhymes_match(h, w, strict_register=True), f"Register leak in {fam['id']}: {h} vs {w}")

        # 3) Model priority across ALL 4 keys BEFORE falling back to `flash-lite`
        four_keys = ["AIzaTestK1_111", "AIzaTestK2_222", "AIzaTestK3_333", "AIzaTestK4_444"]
        attempt_trace = []

        class _MockR:
            def __init__(self, code, text_out=""):
                self.status_code = code
                self.text = '{"error":{"message":"Quota exceeded PerMinute"}}' if code != 200 else ""
                self._text_out = text_out
            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": self._text_out}]}}]}

        tagged_good = f"<title>គុណម្ដាយ</title>\n<poem>\n{good_poem}\n</poem>"

        def _trace_post(url, **kw):
            key_used = (kw.get("headers") or {}).get("x-goog-api-key", "")
            gen_cfg = (kw.get("json") or {}).get("generationConfig", {})
            mdl = url.split("/models/", 1)[1].split(":", 1)[0]
            attempt_trace.append((mdl, key_used, dict(gen_cfg)))
            if mdl in ("gemini-2.5-pro", "gemini-2.5-flash"):
                return _MockR(429)
            return _MockR(200, text_out=tagged_good)

        with patch.dict(os.environ, {"POETRY_MODELS": "", "GEMINI_API_KEY": "", "GEMINI_API_KEYS": ",".join(four_keys)}), \
             patch("gemini_key_manager.get_ordered_keys", return_value=list(four_keys)), \
             patch("http_client.http_post", side_effect=_trace_post):
            ok_c, out_txt, _ = pe._call_gemini_text_once("sys", "usr", temperature=0.70)

        self.assertTrue(ok_c)
        self.assertIn("មាតាបីបម", out_txt)
        # First 4 calls MUST be `gemini-2.5-pro` across all 4 keys with thinkingBudget=2048, maxOutputTokens=4096, no JSON mime
        self.assertEqual([x[0] for x in attempt_trace[:4]], ["gemini-2.5-pro"] * 4)
        self.assertEqual({x[1] for x in attempt_trace[:4]}, set(four_keys))
        for _m, _k, cfg in attempt_trace[:4]:
            self.assertEqual(cfg.get("thinkingConfig"), {"thinkingBudget": 2048})
            self.assertEqual(cfg.get("maxOutputTokens"), 4096)
            self.assertEqual(cfg.get("temperature"), 0.70)
            self.assertNotIn("responseMimeType", cfg)
        # Next 4 calls MUST be `gemini-2.5-flash` across all 4 keys with thinkingBudget=2048, maxOutputTokens=4096, no JSON mime
        self.assertEqual([x[0] for x in attempt_trace[4:8]], ["gemini-2.5-flash"] * 4)
        self.assertEqual({x[1] for x in attempt_trace[4:8]}, set(four_keys))
        for _m, _k, cfg in attempt_trace[4:8]:
            self.assertEqual(cfg.get("thinkingConfig"), {"thinkingBudget": 2048})
            self.assertEqual(cfg.get("maxOutputTokens"), 4096)
            self.assertEqual(cfg.get("temperature"), 0.70)
            self.assertNotIn("responseMimeType", cfg)
        # Only on attempt #9 does it hit `gemini-2.5-flash-lite` (with NO thinkingConfig!)
        self.assertEqual(attempt_trace[8][0], "gemini-2.5-flash-lite")
        self.assertNotIn("thinkingConfig", attempt_trace[8][2])
        self.assertEqual(pe._LAST_DIAG_SCORE["last_fallback_trace"], "pro:429->flash:429->lite:ok")

        # 4) Editor Call 2 test: Call 1 returns broken `7:11 PM` poem -> Call 2 receives exact Python errors
        #    + meaning-review instructions (`រាយមាយ`, `កូនត្រូវទំនេរ`) at temp=0.30 -> selects 0-error Draft 2!
        editor_calls = []
        tagged_711 = f"<title>គុណម្ដាយ</title>\n<poem>\n{poem_711}\n</poem>"

        def _editor_llm(sp, up, temperature=0.70):
            editor_calls.append((sp, up, temperature))
            if len(editor_calls) == 1:
                return True, tagged_711, ""
            return True, tagged_good, ""

        res_ed = pe.generate_poem("kakakati", topic="គុណម្ដាយ", num_stanzas=2, llm_fn=_editor_llm)
        self.assertTrue(res_ed["ok"])
        self.assertEqual(len(editor_calls), 2)
        self.assertAlmostEqual(editor_calls[1][2], 0.30, places=2)
        ed_prompt = editor_calls[1][1]
        self.assertIn("Master Khmer Poet-Editor", ed_prompt)
        self.assertIn("3.4«កាយ»↔5.4«ក្រៃ»", ed_prompt)
        self.assertIn("register_mismatch", ed_prompt)
        self.assertIn("duplicate_rhyme_word_in_stanza", ed_prompt)
        self.assertIn("រាយមាយ", ed_prompt)
        self.assertIn("កូនត្រូវទំនេរ", ed_prompt)
        self.assertEqual(res_ed["score"]["validation"]["errors"], [])
        self.assertEqual(pe._LAST_DIAG_SCORE["last_validation_errors_count"], 0)

    def test_807pm_teacher_poem_hemistich_doubling_rhyme_and_fallback_trace(self):
        import gemini_key_manager as gkm
        gkm.clear_key_cooldowns()

        # 1) All 36 multi-syllable Khmer words exact count verification
        expected_word_counts = {
            "ចំណេះ": 2, "វិសេស": 2, "បង្រៀន": 2, "ប្រកប": 2, "តម្រង់": 2, "សិស្សា": 2,
            "មាគ៌ា": 2, "ទូន្មាន": 2, "កង្វល់": 2, "អត្ថន័យ": 3, "កល្យាណ": 2, "កេរ្តិ៍ឈ្មោះ": 2,
            "សីលធម៌": 2, "សម្ដី": 2, "ជោគជ័យ": 2, "ហឫទ័យ": 3, "ប្រពៃ": 2, "ពន្លឺ": 2,
            "បង្ហាត់": 2, "ជីវិត": 2, "សុខសាន្ត": 2, "ថ្កើងថ្កាន": 2, "តបស្នង": 2, "កតញ្ញូ": 3,
            "វិជ្ជា": 2, "សិក្សា": 2, "អប់រំ": 2, "គុណគ្រូ": 2, "លោកគ្រូ": 2, "ឧស្សាហ៍": 2,
            "ប្រសើរ": 2, "កសាង": 2, "ប្រជា": 2, "មនុស្ស": 2, "អនាគត": 3, "វឌ្ឍនភាព": 4,
            "ទាំង": 1, "សិស្ស": 1, "ដិតជាប់": 2,
        }
        for w, exp_cnt in expected_word_counts.items():
            self.assertEqual(pe.count_khmer_syllables(w), exp_cnt, f"Wrong syllable count for {w}: {pe.split_khmer_syllables(w)}")

        # 2) Bad poem from 8:07 PM (`image_afe1a3.png`) -> `ok == False` + catches ALL 8 hemistich errors + `សព្វសាយសាយ` + strict `-ី` vs `-័យ` vs `-ៃ`
        bad_807 = (
            "លោកគ្រូផ្ដល់ចំណេះ វិសេសឆ្ងាយ\n"
            "បង្រៀនកាយប្រកប សព្វសាយសាយ\n"
            "តម្រង់ផ្លូវសិស្សា មាគ៌ាស្រាយ\n"
            "ទូន្មានកាយកង្វល់ យល់អត្ថន័យ ។\n\n"
            "អប់រំចិត្តកល្យាណ កេរ្តិ៍ឈ្មោះថ្មី\n"
            "សីលធម៌ថ្លៃដិតជាប់ ស្ដាប់សម្ដី\n"
            "កូនសិស្សចាំតបស្នង ជោគជ័យ\n"
            "ចងចាំក្នុងហឫទ័យ ថ្លៃប្រពៃ ។"
        )
        v_bad = pe.validate_poem("peak_bram_pi", bad_807, topic="គុណគ្រូ")
        self.assertFalse(v_bad["ok"])
        self.assertEqual(len(v_bad["hemistich_errors"]), 8, f"Expected all 8 lines flagged for hemistich: {v_bad['hemistich_errors']}")
        joined_h = " | ".join(v_bad["hemistich_errors"])
        self.assertIn("[5, 3]", joined_h)
        self.assertIn("[5, 2]", joined_h)
        self.assertIn("[6, 3]", joined_h)
        # Forced doubling catches glued `សព្វសាយសាយ` -> `សាយសាយ`, while allowing genuine Khmer words
        dbl_hits = pe.has_forced_word_doubling(["បង្រៀនកាយប្រកប សព្វសាយសាយ"])
        self.assertIn("សាយសាយ", dbl_hits)
        self.assertEqual(pe.has_forced_word_doubling(["ពពកបាំងថ្ងៃ", "ងងឹតសូន្យឈឹង", "កកតតនន"]), [])
        # Strict `-ី` vs `-័យ` (o) vs `-ៃ` (a) separation
        self.assertFalse(pe.rhymes_match("អត្ថន័យ", "សម្ដី"))
        self.assertFalse(pe.rhymes_match("អត្ថន័យ", "ថ្មី"))
        self.assertFalse(pe.rhymes_match("សម្ដី", "ជោគជ័យ"))
        self.assertFalse(pe.rhymes_match("ដី", "ន័យ"))
        self.assertFalse(pe.rhymes_match("ជោគជ័យ", "ប្រពៃ"))
        self.assertFalse(pe.rhymes_match("ថ្ងៃ", "ជ័យ"))
        self.assertTrue(pe.rhymes_match("ថ្លៃ", "ប្រពៃ"))
        self.assertTrue(pe.rhymes_match("អត្ថន័យ", "ជោគជ័យ"))
        self.assertTrue(pe.rhymes_match("ជោគជ័យ", "ហឫទ័យ"))

        # 3) Good «គុណគ្រូ» benchmark (`PEAK_BRAM_PI_TEACHER_BENCHMARK`) -> `ok == True`, 0 errors, all `[4, 3]` pass, craft features detected!
        good_st = pe.parse_poem_stanzas(pe.PEAK_BRAM_PI_TEACHER_BENCHMARK)
        v_good = pe.validate_poem("peak_bram_pi", good_st, topic="គុណគ្រូ")
        self.assertTrue(v_good["ok"], f"Good teacher benchmark failed: {v_good}")
        self.assertEqual(v_good["errors"], [])
        self.assertEqual(v_good["hemistich_errors"], [])
        for st in good_st:
            for li, ln in enumerate(st):
                self.assertIsNone(pe.validate_hemistich_segments("peak_bram_pi", ln, line_idx=li))
        sc_good = pe.score_poetic_craft(good_st, "peak_bram_pi", topic="គុណគ្រូ")
        self.assertGreaterEqual(sc_good["internal_rhymes"], 2)  # `កាយ↔ស្ដាយ`, `ត្រិះ↔រិះ`
        self.assertGreaterEqual(sc_good["alliterations"], 3)
        self.assertGreaterEqual(sc_good["parallel_repetitions"], 2)  # `ទាំង...ទាំង`, `រៀន...រៀន`

        # 4) Per-model timeouts (25s pro, 20s flash) + `/poemdiag` displays `last_fallback_trace` & zero secret leak!
        seen_timeouts = []

        class _MockResp807:
            def __init__(self, code, txt=""):
                self.status_code = code
                self.text = '{"error":{"message":"Quota exceeded PerMinute"}}' if code != 200 else ""
                self._txt = txt
            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": self._txt}]}}]}

        tagged_teacher = f"<title>គុណគ្រូ</title>\n<poem>\n{pe.PEAK_BRAM_PI_TEACHER_BENCHMARK}\n</poem>"

        def _post_807(url, **kw):
            mdl = url.split("/models/", 1)[1].split(":", 1)[0]
            seen_timeouts.append((mdl, kw.get("timeout")))
            if mdl == "gemini-2.5-pro":
                return _MockResp807(429)
            return _MockResp807(200, txt=tagged_teacher)

        bot, sent, _ans, _sc = _make_test_bot()
        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false", "POETRY_MODELS": "", "GEMINI_API_KEY": "", "GEMINI_API_KEYS": "AIzaDiagSecretKey999999"}), \
             patch("http_client.http_post", side_effect=_post_807):
            _dispatch_text(bot, "តែងកំណាព្យបទពាក្យ ៧ រឿងគុណគ្រូ ២ វគ្គ", msg_id=80)
            _dispatch_text(bot, "/poemdiag", msg_id=81)
        pro_to = next(t for m, t in seen_timeouts if m == "gemini-2.5-pro")
        flash_to = next(t for m, t in seen_timeouts if m == "gemini-2.5-flash")
        self.assertLessEqual(pro_to[1], 25.0)
        self.assertLessEqual(flash_to[1], 20.0)
        diag_out = sent[-1][1]
        self.assertIn("last_model_used=gemini-2.5-flash", diag_out)
        self.assertIn("last_thinking_budget=2048", diag_out)
        self.assertEqual(pe._LAST_DIAG_SCORE["last_fallback_trace"], "pro:429->flash:ok")
        self.assertIn("last_fallback_trace=pro:429-&gt;flash:ok", diag_out)
        self.assertIn("last_validation_errors_count=0", diag_out)
        self.assertNotIn("AIzaDiagSecretKey", diag_out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
