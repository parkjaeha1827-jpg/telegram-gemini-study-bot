"""
tests/test_cambodia_calendar.py - Unit & Integration Tests for Cambodia Calendar & Holiday Briefing
---------------------------------------------------------------------------------------------------
Verifies:
1. Asia/Phnom_Penh (UTC+7) timezone conversion & Khmer weekday/month/digit formatting.
2. Layer 1 built-in official fixed Cambodia public holidays (Jan 7, Dec 29, 3-day Khmer New Year, etc.).
3. Layer 2 Google Cambodia ICS & Nager.Date API parsers for movable lunar holidays
   (Visak Bochea, Royal Plowing Ceremony, Pchum Ben, Water Festival) + 30-day Redis cache
   + graceful offline fallback without crashing.
4. Weekend toggle (`sun` default vs `sat,sun`) & exact next-holiday countdown (including tomorrow & year rollover).
5. Morning cron (`proactive_service.run_proactive_broadcast`) holiday/weekend/workday greeting adaptation
   + `📅 ប្រតិទិនថ្ងៃនេះ` block (leaving lunch & night slots untouched) + `CRON_SECRET` enforcement.
6. Webhook commands `/today`, `/calendar`, `/holidays`, `/weekend`, `khcal:` inline callbacks,
   `/sync_menu` registry auto-discovery, and `feature_router.audit_route_integrity()`.
"""

from __future__ import annotations

import datetime
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import cambodia_calendar as khcal  # noqa: E402


SAMPLE_GOOGLE_KH_ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Google Inc//Google Calendar 70.9054//EN
BEGIN:VEVENT
DTSTART;VALUE=DATE:20270214
DTEND;VALUE=DATE:20270215
SUMMARY:Valentine's Day
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20270520
DTEND;VALUE=DATE:20270521
SUMMARY:Visak Bochea
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20270524
DTEND;VALUE=DATE:20270525
SUMMARY:Royal Plowing Ceremony
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20270929
DTEND;VALUE=DATE:20271002
SUMMARY:Pchum Ben
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20271031
DTEND;VALUE=DATE:20271101
SUMMARY:Halloween
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20271112
DTEND;VALUE=DATE:20271115
SUMMARY:Water Festival
END:VEVENT
END:VCALENDAR
"""


class _FakeHttpResp:
    def __init__(self, status_code: int = 200, text: str = "", payload=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text else (json.dumps(payload, ensure_ascii=False) if payload is not None else "")

    def json(self):
        if self._payload is not None:
            return self._payload
        return json.loads(self.text)


class TestCambodiaCalendar(unittest.TestCase):
    def setUp(self):
        khcal.reset_calendar_caches()

    def tearDown(self):
        khcal.reset_calendar_caches()

    def test_01_phnom_penh_timezone_and_khmer_date_formatting(self):
        # 2027-01-02 00:00 UTC == 2027-01-02 07:00 ICT (Saturday)
        utc_morning = datetime.datetime(2027, 1, 2, 0, 0, 0, tzinfo=datetime.timezone.utc)
        local_dt = khcal.get_cambodia_now(utc_morning)
        self.assertEqual(local_dt.hour, 7)
        self.assertEqual(local_dt.date(), datetime.date(2027, 1, 2))
        self.assertEqual(khcal.format_khmer_date(utc_morning), "ថ្ងៃសៅរ៍ ទី០២ ខែមករា ឆ្នាំ២០២៧")

        # 2027-01-06 20:00 UTC == 2027-01-07 03:00 ICT (Thursday, Victory Day in Cambodia!)
        utc_cross_day = datetime.datetime(2027, 1, 6, 20, 0, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(khcal.format_khmer_date(utc_cross_day), "ថ្ងៃព្រហស្បតិ៍ ទី០៧ ខែមករា ឆ្នាំ២០២៧")

        # All 12 Khmer months & 7 weekdays render cleanly
        for m in range(1, 13):
            s = khcal.format_khmer_date(datetime.date(2027, m, 15))
            self.assertIn(khcal.KHMER_MONTHS[m], s)
            self.assertIn("ឆ្នាំ២០២៧", s)

    def test_02_official_fixed_holidays_and_multiday_streak(self):
        # 2027-01-07 -> Victory Day
        b_jan7 = khcal.format_khmer_calendar_briefing(datetime.date(2027, 1, 7), allow_network=False)
        self.assertIn("ថ្ងៃព្រហស្បតិ៍ ទី០៧ ខែមករា ឆ្នាំ២០២៧", b_jan7)
        self.assertIn("🎉 ស្ថានភាព៖ ឈប់សម្រាក! (ថ្ងៃឈប់សម្រាកផ្លូវការ)", b_jan7)
        self.assertIn("🎊 ពិធីបុណ្យ៖ ទិវាជ័យជម្នះលើរបបប្រល័យពូជសាសន៍", b_jan7)

        # 2027-12-29 -> Peace Day in Cambodia
        b_dec29 = khcal.format_khmer_calendar_briefing(datetime.date(2027, 12, 29), allow_network=False)
        self.assertIn("🎉 ស្ថានភាព៖ ឈប់សម្រាក! (ថ្ងៃឈប់សម្រាកផ្លូវការ)", b_dec29)
        self.assertIn("ទិវាសន្តិភាពនៅកម្ពុជា", b_dec29)
        # Next holiday after Dec 29 rolls over cleanly to Jan 1, 2028 (3 days left)
        self.assertIn("នៅសល់ 3 ថ្ងៃទៀត — ទិវាចូលឆ្នាំសកល", b_dec29)

        # 3-day Khmer New Year (Apr 14, 15, 16) shows consecutive day count (ថ្ងៃទី ១/៣ .. ៣/៣)
        b_kny1 = khcal.format_khmer_calendar_briefing(datetime.date(2027, 4, 14), allow_network=False)
        b_kny2 = khcal.format_khmer_calendar_briefing(datetime.date(2027, 4, 15), allow_network=False)
        b_kny3 = khcal.format_khmer_calendar_briefing(datetime.date(2027, 4, 16), allow_network=False)
        self.assertIn("ពិធីបុណ្យចូលឆ្នាំថ្មី ប្រពៃណីជាតិ (ថ្ងៃទី ១/៣)", b_kny1)
        self.assertIn("ពិធីបុណ្យចូលឆ្នាំថ្មី ប្រពៃណីជាតិ (ថ្ងៃទី ២/៣)", b_kny2)
        self.assertIn("ពិធីបុណ្យចូលឆ្នាំថ្មី ប្រពៃណីជាតិ (ថ្ងៃទី ៣/៣)", b_kny3)
        # Next holiday from KNY Day 1 skips KNY Days 2-3 and points to May 1 Labour Day!
        self.assertIn("ទិវាពលកម្មអន្តរជាតិ", b_kny1)

    def test_03_ics_nager_parsers_redis_30d_cache_and_offline_fallback(self):
        # 1) Google ICS parser maps Visak, Royal Plowing, 3-day Pchum Ben, 3-day Water Festival & drops non-official noise
        parsed_ics = khcal.parse_google_kh_ics(SAMPLE_GOOGLE_KH_ICS, 2027)
        self.assertEqual(parsed_ics.get("2027-05-20"), "ពិធីបុណ្យពិសាខបូជា")
        self.assertEqual(parsed_ics.get("2027-05-24"), "ព្រះរាជពិធីច្រត់ព្រះនង្គ័ល")
        self.assertEqual(parsed_ics.get("2027-09-29"), "ពិធីបុណ្យភ្ជុំបិណ្ឌ")
        self.assertEqual(parsed_ics.get("2027-09-30"), "ពិធីបុណ្យភ្ជុំបិណ្ឌ")
        self.assertEqual(parsed_ics.get("2027-10-01"), "ពិធីបុណ្យភ្ជុំបិណ្ឌ")
        self.assertEqual(parsed_ics.get("2027-11-12"), "ព្រះរាជពិធីបុណ្យអុំទូក បណ្ដែតប្រទីប និងសំពះព្រះខែ អកអំបុក")
        self.assertEqual(parsed_ics.get("2027-11-14"), "ព្រះរាជពិធីបុណ្យអុំទូក បណ្ដែតប្រទីប និងសំពះព្រះខែ អកអំបុក")
        self.assertNotIn("2027-02-14", parsed_ics)
        self.assertNotIn("2027-10-31", parsed_ics)

        # 2) Nager.Date fallback triggers when Google ICS fails
        nager_payload = [
            {"date": "2027-05-20", "name": "Visak Bochea Day"},
            {"date": "2027-09-29", "name": "Pchum Ben Festival"},
            {"date": "2027-11-12", "name": "Water Festival"},
        ]

        def _ics_fail_nager_ok(url, **kw):
            if "calendar.google.com" in url:
                raise ConnectionError("ics_unreachable")
            return _FakeHttpResp(200, payload=nager_payload)

        dyn_nager = khcal.fetch_dynamic_movable_holidays(2027, http_get_fn=_ics_fail_nager_ok)
        self.assertEqual(dyn_nager.get("2027-05-20"), "ពិធីបុណ្យពិសាខបូជា")
        self.assertEqual(dyn_nager.get("2027-09-29"), "ពិធីបុណ្យភ្ជុំបិណ្ឌ")
        self.assertEqual(dyn_nager.get("2027-11-12"), "ព្រះរាជពិធីបុណ្យអុំទូក បណ្ដែតប្រទីប និងសំពះព្រះខែ អកអំបុក")

        # 3) Total network outage NEVER crashes -> gracefully uses Layer 1 + fallback movable holidays
        def _all_fail(url, **kw):
            raise TimeoutError("offline_simulated")

        merged_offline = khcal.get_cambodia_holidays_for_year(2027, allow_network=True, http_get_fn=_all_fail)
        self.assertEqual(merged_offline.get("2027-01-07"), "ទិវាជ័យជម្នះលើរបបប្រល័យពូជសាសន៍")
        self.assertEqual(merged_offline.get("2027-12-29"), "ទិវាសន្តិភាពនៅកម្ពុជា")
        self.assertEqual(merged_offline.get("2027-05-20"), "ពិធីបុណ្យពិសាខបូជា")
        self.assertEqual(merged_offline.get("2027-11-12"), "ព្រះរាជពិធីបុណ្យអុំទូក បណ្ដែតប្រទីប និងសំពះព្រះខែ អកអំបុក")

        # 4) Redis 30-day caching (`cal:kh:holidays:2027`, EX 2592000)
        redis_store = {}
        redis_ttls = {}

        def _fake_http_get(url, headers=None, timeout=None):
            if "/get/" in url:
                k = url.split("/get/", 1)[1]
                return _FakeHttpResp(200, payload={"result": redis_store.get(k)})
            if "calendar.google.com" in url:
                return _FakeHttpResp(200, text=SAMPLE_GOOGLE_KH_ICS)
            return _FakeHttpResp(404)

        def _fake_http_post(url, headers=None, json=None, data=None, timeout=None):
            if url.endswith("/pipeline") and isinstance(json, list):
                for cmd in json:
                    if cmd[0] == "SET":
                        redis_store[cmd[1]] = cmd[2]
                        if len(cmd) >= 5 and cmd[3] == "EX":
                            redis_ttls[cmd[1]] = cmd[4]
                return _FakeHttpResp(200, payload=[{"result": "OK"}])
            return _FakeHttpResp(200, payload={"result": "OK"})

        khcal.reset_calendar_caches()
        env_r = {"UPSTASH_REDIS_REST_URL": "https://fake.upstash.io", "UPSTASH_REDIS_REST_TOKEN": "tok"}
        with patch.dict(os.environ, env_r), \
             patch("http_client.http_get", side_effect=_fake_http_get), \
             patch("http_client.http_post", side_effect=_fake_http_post):
            h27 = khcal.get_cambodia_holidays_for_year(2027, allow_network=True)
        self.assertIn("cal:kh:holidays:2027", redis_store)
        self.assertEqual(redis_ttls.get("cal:kh:holidays:2027"), 30 * 86400)
        self.assertEqual(h27.get("2027-09-30"), "ពិធីបុណ្យភ្ជុំបិណ្ឌ")

    def test_04_weekend_toggle_and_next_holiday_countdown(self):
        # Saturday 2027-01-02: workday under default `sun`, weekend under `sat,sun`!
        sat = datetime.date(2027, 1, 2)
        b_sun_only = khcal.format_khmer_calendar_briefing(sat, weekend_days="sun", allow_network=False)
        b_sat_sun = khcal.format_khmer_calendar_briefing(sat, weekend_days="sat,sun", allow_network=False)
        self.assertIn("💼 ស្ថានភាព៖ ថ្ងៃធ្វើការធម្មតា", b_sun_only)
        self.assertIn("🛋️ ស្ថានភាព៖ ឈប់សម្រាកចុងសប្ដាហ៍!", b_sat_sun)

        # Sunday 2027-01-03 -> Weekend + exact 4 days left to Jan 7 Victory Day!
        sun = datetime.date(2027, 1, 3)
        b_jan3 = khcal.format_khmer_calendar_briefing(sun, weekend_days="sun", allow_network=False)
        self.assertIn("🛋️ ស្ថានភាព៖ ឈប់សម្រាកចុងសប្ដាហ៍!", b_jan3)
        self.assertIn("⏳ ថ្ងៃឈប់បន្ទាប់៖ នៅសល់ 4 ថ្ងៃទៀត — ទិវាជ័យជម្នះលើរបបប្រល័យពូជសាសន៍", b_jan3)

        # Wednesday 2027-01-06 -> Tomorrow is Jan 7 Victory Day!
        eve = datetime.date(2027, 1, 6)
        b_jan6 = khcal.format_khmer_calendar_briefing(eve, weekend_days="sun", allow_network=False)
        self.assertIn("💼 ស្ថានភាព៖ ថ្ងៃធ្វើការធម្មតា", b_jan6)
        self.assertIn("🎉 ស្អែកឈប់សម្រាក៖ ទិវាជ័យជម្នះលើរបបប្រល័យពូជសាសន៍!", b_jan6)

    def test_05_morning_cron_broadcast_includes_calendar_and_cron_secret_intact(self):
        import proactive_service as prs

        with tempfile.TemporaryDirectory() as td:
            store = prs.AutoChatStore(storage_path=os.path.join(td, "ac_cal.json"))
            user_sun = 777101
            user_satsun = 777102
            store._save_record(user_sun, {"chat_id": str(user_sun), "proactive_enabled": True, "last_language": "km", "last_sent": {}})
            store._save_record(user_satsun, {"chat_id": str(user_satsun), "proactive_enabled": True, "last_language": "km", "last_sent": {}})

            khcal.set_user_weekend_mode(user_sun, "sun")
            khcal.set_user_weekend_mode(user_satsun, "sat,sun")

            delivered = []

            def _mock_tg(url, **kw):
                if "/sendMessage" in str(url):
                    delivered.append(kw.get("json") or {})
                r = MagicMock(status_code=200, text='{"ok": true}')
                r.json.return_value = {"ok": True}
                return r

            class _Mem:
                def add_proactive_model_message(self, *a, **k):
                    pass

            # 1) Morning broadcast on Saturday 2027-01-02 07:00 ICT -> adapts per user weekend mode!
            sat_7am = datetime.datetime(2027, 1, 2, 7, 0, tzinfo=khcal.get_cambodia_tz())
            with patch.object(khcal, "fetch_dynamic_movable_holidays", return_value={}), \
                 patch("proactive_service.http_post", side_effect=_mock_tg):
                prs.run_proactive_broadcast(
                    slot="morning",
                    target_chat_ids=[user_sun, user_satsun],
                    force=True,
                    bot_token="123456:TEST_CAL_TOK",
                    store=store,
                    memory=_Mem(),
                    polish_with_ai=False,
                    now_dt=sat_7am,
                )

            by_cid = {d["chat_id"]: d["text"] for d in delivered}
            self.assertIn("📅 ប្រតិទិនថ្ងៃនេះ៖ ថ្ងៃសៅរ៍ ទី០២ ខែមករា ឆ្នាំ២០២៧", by_cid[user_sun])
            self.assertIn("💼 ស្ថានភាព៖ ថ្ងៃធ្វើការធម្មតា", by_cid[user_sun])
            self.assertIn("📅 ប្រតិទិនថ្ងៃនេះ៖ ថ្ងៃសៅរ៍ ទី០២ ខែមករា ឆ្នាំ២០២៧", by_cid[user_satsun])
            self.assertIn("🛋️ ស្ថានភាព៖ ឈប់សម្រាកចុងសប្ដាហ៍!", by_cid[user_satsun])
            self.assertIn("ដេកលេងបន្តិចទៀតក៏បានដែរ", by_cid[user_satsun])

            # 2) Morning broadcast on Official Holiday 2027-01-07 07:00 ICT
            delivered.clear()
            jan7_7am = datetime.datetime(2027, 1, 7, 7, 0, tzinfo=khcal.get_cambodia_tz())
            with patch.object(khcal, "fetch_dynamic_movable_holidays", return_value={}), \
                 patch("proactive_service.http_post", side_effect=_mock_tg):
                prs.run_proactive_broadcast(
                    slot="morning",
                    target_chat_ids=[user_sun],
                    force=True,
                    bot_token="123456:TEST_CAL_TOK",
                    store=store,
                    memory=_Mem(),
                    polish_with_ai=False,
                    now_dt=jan7_7am,
                )
            self.assertEqual(len(delivered), 1)
            self.assertIn("ដេកលេងបន្តិចទៀតក៏បានដែរ", delivered[0]["text"])
            self.assertIn("🎉 ស្ថានភាព៖ ឈប់សម្រាក! (ថ្ងៃឈប់សម្រាកផ្លូវការ)", delivered[0]["text"])
            self.assertIn("ទិវាជ័យជម្នះលើរបបប្រល័យពូជសាសន៍", delivered[0]["text"])

            # 3) Night slot stays untouched (no calendar block appended)
            delivered.clear()
            with patch("proactive_service.http_post", side_effect=_mock_tg):
                prs.run_proactive_broadcast(
                    slot="night",
                    target_chat_ids=[user_sun],
                    force=True,
                    bot_token="123456:TEST_CAL_TOK",
                    store=store,
                    memory=_Mem(),
                    polish_with_ai=False,
                    now_dt=jan7_7am,
                )
            self.assertEqual(len(delivered), 1)
            self.assertNotIn("📅 ប្រតិទិនថ្ងៃនេះ", delivered[0]["text"])

        # 4) Cron secret guard still blocks unauthorized `/api/proactive` calls & zero `aiplatform` in proactive_service.py!
        with patch.dict(os.environ, {"CRON_SECRET": "super_secret_cron_99"}):
            self.assertFalse(prs.is_authorized_proactive_request({}, {})[0])
            self.assertFalse(prs.is_authorized_proactive_request({"Authorization": "Bearer wrong"}, {})[0])
            self.assertTrue(prs.is_authorized_proactive_request({"Authorization": "Bearer super_secret_cron_99"}, {})[0])

        with open(os.path.join(ROOT_DIR, "proactive_service.py"), "r", encoding="utf-8") as psf:
            self.assertNotIn("aiplatform.googleapis.com", psf.read())

    def test_06_webhook_commands_callbacks_menu_and_route_integrity(self):
        import bot_core
        import feature_router
        import help_registry

        sent_msgs = []
        edited_msgs = []
        answered = []

        bot = bot_core.TelegramBot("123456:TEST_CAL_WEBHOOK")
        bot.send_message = lambda chat_id, text, reply_to_message_id=None, reply_markup=None, parse_mode=None: (
            sent_msgs.append({"chat_id": chat_id, "text": text, "markup": reply_markup}) or True
        )
        bot.edit_message_text = lambda chat_id, message_id, text, reply_markup=None, parse_mode=None: (
            edited_msgs.append({"chat_id": chat_id, "message_id": message_id, "text": text, "markup": reply_markup}) or True
        )
        bot.answer_callback_query = lambda cq_id, text="", show_alert=False: (
            answered.append({"id": cq_id, "text": text}) or True
        )
        bot.send_chat_action = lambda *a, **k: True

        cid = 777202
        with patch.dict(os.environ, {"BOT_ACCESS_LOCK_ENABLED": "false"}), \
             patch.object(khcal, "fetch_dynamic_movable_holidays", return_value={}):
            # /today & /calendar
            bot.handle_update({"update_id": 9501, "message": {"chat": {"id": cid, "type": "private"}, "from": {"id": cid}, "message_id": 1, "text": "/today"}})
            self.assertTrue(any("📅 ប្រតិទិនថ្ងៃនេះ" in m["text"] for m in sent_msgs))

            sent_msgs.clear()
            bot.handle_update({"update_id": 9502, "message": {"chat": {"id": cid, "type": "private"}, "from": {"id": cid}, "message_id": 2, "text": "/calendar"}})
            self.assertTrue(any("📅 ប្រតិទិនថ្ងៃនេះ" in m["text"] for m in sent_msgs))

            # /holidays 2027
            sent_msgs.clear()
            bot.handle_update({"update_id": 9503, "message": {"chat": {"id": cid, "type": "private"}, "from": {"id": cid}, "message_id": 3, "text": "/holidays 2027"}})
            self.assertEqual(len(sent_msgs), 1)
            self.assertIn("ទិវាជ័យជម្នះលើរបបប្រល័យពូជសាសន៍", sent_msgs[0]["text"])
            self.assertIn("ទិវាសន្តិភាពនៅកម្ពុជា", sent_msgs[0]["text"])
            self.assertIn("ពិធីបុណ្យភ្ជុំបិណ្ឌ", sent_msgs[0]["text"])

            # /weekend -> inline keyboard with 2 options
            sent_msgs.clear()
            bot.handle_update({"update_id": 9504, "message": {"chat": {"id": cid, "type": "private"}, "from": {"id": cid}, "message_id": 4, "text": "/weekend"}})
            self.assertEqual(len(sent_msgs), 1)
            btns = [b["callback_data"] for r in sent_msgs[0]["markup"]["inline_keyboard"] for b in r]
            self.assertEqual(btns, ["khcal:wk:sun", "khcal:wk:sat_sun"])

            # Callback toggle `khcal:wk:sat_sun` -> persists & edits message cleanly
            bot.handle_update({
                "update_id": 9505,
                "callback_query": {
                    "id": "cq_wk_1",
                    "from": {"id": cid, "first_name": "Dara"},
                    "data": "khcal:wk:sat_sun",
                    "message": {"message_id": 40, "chat": {"id": cid, "type": "private"}},
                },
            })
            self.assertEqual(khcal.get_user_weekend_mode(cid), "sat,sun")
            self.assertEqual(len(edited_msgs), 1)
            self.assertIn("ឈប់ថ្ងៃសៅរ៍ និងអាទិត្យ", edited_msgs[0]["text"])

            # Callback toggle back to `khcal:wk:sun`
            bot.handle_update({
                "update_id": 9506,
                "callback_query": {
                    "id": "cq_wk_2",
                    "from": {"id": cid, "first_name": "Dara"},
                    "data": "khcal:wk:sun",
                    "message": {"message_id": 40, "chat": {"id": cid, "type": "private"}},
                },
            })
            self.assertEqual(khcal.get_user_weekend_mode(cid), "sun")

        # Route integrity & `/sync_menu` registry discovery
        audit = feature_router.audit_route_integrity()
        self.assertEqual(audit["duplicate_callbacks"], [])
        self.assertEqual(audit["shadow_conflicts"], [])
        self.assertIn("khcal:", audit["callback_prefixes"])

        caps = {c.get("command") for c in help_registry.build_capability_registry()}
        for must_cmd in ("/today", "/holidays", "/weekend"):
            self.assertIn(must_cmd, caps)
        menu_cmds = {item["command"] for item in help_registry.build_telegram_commands_payload()}
        for must_menu in ("today", "holidays", "weekend"):
            self.assertIn(must_menu, menu_cmds)


if __name__ == "__main__":
    unittest.main(verbosity=2)
