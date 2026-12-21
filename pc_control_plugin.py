"""
pc_control_plugin.py - Voice-Controlled Full-Desktop AI Agent Cloud Plugin (/pc)
================================================================================
Modular plugin for Vercel Telegram Bot (`feature_router.py` + `api/index.py`):
- Strictly locked to `PC_OWNER_TELEGRAM_ID` (fail-closed if unset or mismatched).
- Multimodal Khmer/English Voice & Text understanding via `gemini_key_manager` + `model_config`
  (never sends `thinkingConfig` to `*-lite` models).
- Dispatches quick actions & multi-step GUI tasks into `pc_queue_adapter` (no `/tmp` dependency).
- Exposes HMAC-SHA256 authenticated API handlers for `/api/pc/*`.
"""

from __future__ import annotations

import base64
import html as _html
import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple


PC_FORCE_REPLY_MARKER = "💻 <b>បញ្ជាកុំព្យូទ័រ (Voice / Text PC Control)</b>"

BOT_CAPABILITIES = [
    {
        "category": "system",
        "command": "/pc",
        "aliases": [],
        "short_desc": "បញ្ជាកុំព្យូទ័រ Windows ដោយសំឡេងខ្មែរ/អង់គ្លេស ឬអក្សរ (AI Vision)",
        "usage": "/pc <បញ្ជា> ឬផ្ញើ Voice Note ភ្ជាប់ Caption /pc",
        "example": "/pc បើក Chrome រួចស្វែងរកព័ត៌មានកម្ពុជា",
        "menu_visible": True,
        "priority": 45,
    },
    {
        "category": "system",
        "command": "/pc_screen",
        "aliases": [],
        "short_desc": "ថតអេក្រង់កុំព្យូទ័របច្ចុប្បន្នផ្ញើមក Telegram ភ្លាមៗ",
        "usage": "/pc_screen",
        "example": "/pc_screen",
        "menu_visible": True,
        "priority": 46,
    },
    {
        "category": "system",
        "command": "/pc_status",
        "aliases": ["/pc_pause", "/pc_resume"],
        "short_desc": "ពិនិត្យស្ថានភាព PC Agent (Online/Offline, ការងារ, /pc_pause, /pc_resume)",
        "usage": "/pc_status",
        "example": "/pc_status",
        "menu_visible": True,
        "priority": 47,
    },
    {
        "category": "system",
        "command": "/pc_stop",
        "aliases": ["/pc_continue", "/pc_autosend", "/pc_off", "/exit_pc"],
        "short_desc": "បញ្ឈប់ (/pc_stop), បន្ត (/pc_continue), បិទ PC Mode (/pc_off), ឬ /pc_autosend",
        "usage": "/pc_stop | /pc_continue | /pc_off | /pc_autosend on|off",
        "example": "/pc_off",
        "menu_visible": True,
        "priority": 48,
    },
    {
        "category": "system",
        "command": "/pc_apps",
        "aliases": ["/pc_apps_refresh"],
        "short_desc": "មើលបញ្ជីកម្មវិធីលើ PC (/pc_apps) ឬស្កេនឡើងវិញ (/pc_apps_refresh)",
        "usage": "/pc_apps [keyword] | /pc_apps_refresh",
        "example": "/pc_apps",
        "menu_visible": True,
        "priority": 49,
    },
]


# ---------------------------------------------------------------------------
# Strict Owner Telegram ID Authorization (Fail-Closed)
# ---------------------------------------------------------------------------

def get_owner_telegram_ids() -> List[str]:
    raw = (os.environ.get("PC_OWNER_TELEGRAM_ID") or "").strip()
    if not raw:
        return []
    return [tok.strip() for tok in raw.split(",") if tok.strip()]


def is_pc_owner(user_id: Any = None, chat_id: Any = None) -> bool:
    """
    Strictly verifies caller identity against `PC_OWNER_TELEGRAM_ID`.
    Always returns False (fail-closed) when `PC_OWNER_TELEGRAM_ID` is empty or does not match.
    """
    owners = get_owner_telegram_ids()
    if not owners:
        return False
    effective = user_id if user_id is not None else chat_id
    if effective is None:
        return False
    return str(effective).strip() in owners


def _reject_non_owner(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    user_id: Any = None,
) -> None:
    owners = get_owner_telegram_ids()
    eff_id = user_id if user_id is not None else chat_id
    if not owners:
        msg = (
            "🔒 មុខងារបញ្ជាកុំព្យូទ័រ (`/pc`) មិនទាន់បានកំណត់ `PC_OWNER_TELEGRAM_ID` នៅលើ Vercel ទេ។\n"
            f"សូមកំណត់ <code>PC_OWNER_TELEGRAM_ID={_html.escape(str(eff_id))}</code> ដើម្បីការពារសុវត្ថិភាព។"
        )
    else:
        msg = "⛔ <b>បដិសេធសិទ្ធិ៖</b> មុខងារ <code>/pc</code> អាចប្រើបានសម្រាប់តែម្ចាស់កុំព្យូទ័រ (Owner) ម្នាក់គត់!"
    bot.send_message(chat_id, msg, reply_to_message_id=message_id, parse_mode="HTML")


def is_pc_force_reply(reply_to_msg: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(reply_to_msg, dict):
        return False
    txt = str(reply_to_msg.get("text") or reply_to_msg.get("caption") or "")
    return "បញ្ជាកុំព្យូទ័រ (Voice / Text PC Control)" in txt


# ---------------------------------------------------------------------------
# Voice & Text Intent Understanding (Gemini Flash + Key Rotation)
# ---------------------------------------------------------------------------

_SIMPLE_APP_ALIASES: Dict[str, str] = {
    "ក្រូម": "chrome",
    "ក្រោម": "chrome",
    "គូហ្គលក្រូម": "chrome",
    "ហ្គូហ្គលក្រូម": "chrome",
    "chrome": "chrome",
    "google chrome": "chrome",
    "វើដ": "word",
    "វើត": "word",
    "វ៉ើដ": "word",
    "word": "word",
    "ms word": "word",
    "អ៊ិចសែល": "excel",
    "អុិចសែល": "excel",
    "អេចសែល": "excel",
    "អិចសែល": "excel",
    "excel": "excel",
    "ផៅវើភ័ញ": "powerpoint",
    "ផៅវើផញ": "powerpoint",
    "ផៅវើផ័ញ": "powerpoint",
    "powerpoint": "powerpoint",
    "តេលេក្រាម": "telegram",
    "តេឡេក្រាម": "telegram",
    "ទាក់ទាំដ្រាម": "telegram",
    "តេលេក្រាម៉": "telegram",
    "telegram": "telegram",
    "ខេបខាត់": "capcut",
    "ខាប់ខាត់": "capcut",
    "capcut": "capcut",
    "notepad": "notepad",
    "ណូតផែដ": "notepad",
    "ណូតផេត": "notepad",
    "ណូតផាត": "notepad",
    "calculator": "calculator",
    "ម៉ាស៊ីនគិតលេខ": "calculator",
    "calc": "calculator",
    "settings": "settings",
    "ការកំណត់": "settings",
    "edge": "edge",
    "explorer": "explorer",
    "vscode": "vscode",
    "វីអេសកូដ": "vscode",
}


def _classify_text_intent_fast(text: str) -> Dict[str, Any]:
    """Fast local classifier for obvious quick commands without spending an LLM roundtrip."""
    clean = (text or "").strip()
    low = clean.lower()

    if any(k in low for k in ("screenshot", "ថតអេក្រង់", "មើលអេក្រង់", "screen shot")):
        return {
            "heard_text": clean,
            "intent_type": "quick_action",
            "normalized_goal": clean,
            "quick_action": "screenshot",
            "quick_params": {},
        }
    if any(k in low for k in ("system info", "cpu", "ram", "battery", "ថ្ម", "ព័ត៌មានម៉ាស៊ីន")):
        return {
            "heard_text": clean,
            "intent_type": "quick_action",
            "normalized_goal": clean,
            "quick_action": "system_info",
            "quick_params": {},
        }
    if any(k in low for k in ("បិទសំឡេង", "mute volume", "mute audio")):
        return {
            "heard_text": clean,
            "intent_type": "quick_action",
            "normalized_goal": clean,
            "quick_action": "volume_mute",
            "quick_params": {},
        }
    m_vol = re.search(r"(?:សំឡេង|volume)\s*(?:ទៅ|to|=)?\s*(\d{1,3})\s*%?", low)
    if m_vol:
        lvl = max(0, min(100, int(m_vol.group(1))))
        return {
            "heard_text": clean,
            "intent_type": "quick_action",
            "normalized_goal": clean,
            "quick_action": "volume_set",
            "quick_params": {"level": lvl},
        }
    has_multi_step_hint = any(
        w in low for w in ("ហើយ", "រួច", "និង", "ស្វែងរក", "បង្កើត", "តារាង", "ស្លាយ", "វាយ", "ផ្ញើ", "ឆាត", "search", "create", "chat", "send")
    )
    if not has_multi_step_hint and any(w in low for w in ("បើក", "open", "focus", "launch")):
        for alias, app_key in _SIMPLE_APP_ALIASES.items():
            if alias in low:
                return {
                    "heard_text": clean,
                    "intent_type": "quick_action",
                    "normalized_goal": clean,
                    "quick_action": "focus_or_launch_app",
                    "quick_params": {"app_key": app_key},
                }
    return {
        "heard_text": clean,
        "intent_type": "desktop_task",
        "normalized_goal": clean,
        "quick_action": "",
        "quick_params": {},
    }


def _extract_json_dict(raw_text: str) -> Optional[Dict[str, Any]]:
    s = (raw_text or "").strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.IGNORECASE | re.DOTALL).strip()
    m = re.search(r"\{[\s\S]*\}", s)
    cand = m.group(0) if m else s
    try:
        obj = json.loads(cand)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _gemini_generate_urls(model_name: str, api_key: str) -> List[str]:
    clean_model = model_name[len("models/"):] if model_name.startswith("models/") else model_name
    clean_key = (api_key or "").strip()
    primary = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_model}:generateContent?key={clean_key}"
    if clean_key.startswith("AQ."):
        return [
            primary,
            f"https://aiplatform.googleapis.com/v1/publishers/google/models/{clean_model}:generateContent?key={clean_key}",
        ]
    return [primary]


def interpret_pc_voice_or_text(
    audio_bytes: Optional[bytes] = None,
    mime_type: str = "audio/ogg",
    text_hint: str = "",
) -> Tuple[bool, Dict[str, Any], str]:
    """
    Transcribes Cambodian Khmer / English voice note using `gemini_key_manager` & `model_config`
    (supporting both `AQ.` Vertex Express and `AIza` keys) and classifies as `quick_action` or `desktop_task`.
    Strictly avoids sending `thinkingConfig` to `*-lite` models.
    """
    if not audio_bytes:
        parsed = _classify_text_intent_fast(text_hint)
        return True, parsed, ""

    import requests
    import gemini_key_manager as _gkm
    import model_config as _mc

    keys = _gkm.get_all_gemini_keys()
    if not keys:
        return False, {}, "មិនទាន់បានកំណត់ GEMINI_API_KEY នៅលើ Vercel ទេ។"
    healthy_keys = _gkm.filter_healthy_keys(keys, advance_rotation=True)

    smart = _mc.get_smart_models()
    ordered_models = tuple(
        dict.fromkeys([
            "gemini-3-flash-preview",
            *(m for m in smart if not _mc.is_lite_model(m)),
            *(m for m in smart if _mc.is_lite_model(m)),
        ])
    )

    synced_apps: List[str] = []
    try:
        import pc_queue_adapter as _pq
        snap = _pq.get_status_snapshot()
        synced_apps = list(snap.get("installed_apps_summary") or [])[:120]
    except Exception:
        synced_apps = []
    apps_line = (
        "កម្មវិធីពិតលើកុំព្យូទ័រ៖ " + ", ".join(synced_apps)
        if synced_apps
        else "កម្មវិធីគោល៖ Chrome, Word, Excel, PowerPoint, Telegram, CapCut, VS Code, Notepad, Calculator, Settings"
    )

    hint_line = f'\nតម្រុយអក្សរពីអ្នកប្រើ៖ "{text_hint}"' if text_hint else ""
    prompt = (
        "អ្នកគឺជាអ្នកស្ដាប់បញ្ជាកុំព្យូទ័រ Hybrid Desktop + Office + Chrome + Telegram Assistant (km-KH / en-US)។\n"
        f"{apps_line}\n"
        "សូមស្ដាប់សារសំឡេងភាសាខ្មែរ ឬអង់គ្លេសនេះឱ្យត្រឹមត្រូវសុក្រឹត្យ ១០០% (ហាមស្មានផ្ដេសផ្ដាស) រួចឆ្លើយជា JSON តែមួយប៉ុណ្ណោះ៖\n"
        "{\n"
        '  "raw_transcript": "<ពាក្យពិតដែលឮជាក់ស្ដែង>",\n'
        '  "heard_text": "<អត្ថបទដែលកែឈ្មោះកម្មវិធីត្រឹមត្រូវ>",\n'
        '  "confidence": "high|medium|low",\n'
        '  "intent_type": "quick_action" ឬ "desktop_task",\n'
        '  "normalized_goal": "<corrected_goal — គោលដៅការងារលម្អិតច្បាស់លាស់សម្រាប់ Desktop Vision Agent>",\n'
        '  "quick_action": "<screenshot|volume_set|volume_up|volume_down|volume_mute|media_play_pause|media_next|system_info|focus_or_launch_app|close_app|chrome_open ឬ ទទេ>",\n'
        '  "quick_params": {}\n'
        "}\n"
        "ច្បាប់សំខាន់ៗពេលបម្លែងសំឡេង៖\n"
        "1) រក្សាឈ្មោះមនុស្សជាខ្មែរ/អង់គ្លេសឱ្យត្រូវ (ឧ. «អេង ចាន់ថា», «Eng Chantha»), អត្ថបទដែលត្រូវវាយ, ឈ្មោះ Column/Row តារាង, និងលេខទិន្នន័យឱ្យបានពេញលេញ។\n"
        "2) កែឈ្មោះកម្មវិធីខ្មែរ/សំឡេងច្រឡំឱ្យត្រូវនឹងបញ្ជីកម្មវិធីពិត៖ ក្រូម/ក្រោម=Chrome, វើដ/វើត=Word, អ៊ិចសែល/អេចសែល=Excel, ផៅវើភ័ញ=PowerPoint, តេលេក្រាម/តេឡេក្រាម/ទាក់ទាំដ្រាម=Telegram, ខេបខាត់=CapCut។\n"
        "3) បើគ្រាន់តែសុំថតអេក្រង់ បិទ/បើកសំឡេង មើល CPU/RAM ឬគ្រាន់តែបើក/បិទកម្មវិធី ១ (`focus_or_launch_app` / `close_app` with `app_key`) -> ដាក់ `quick_action`។\n"
        "4) បើសុំធ្វើការងារកម្រិតបំណងធំ (Autonomous Goal ឧ. «ធ្វើតារាង Excel ...», «សរសេររបាយការណ៍ Word ...», «ធ្វើស្លាយ PowerPoint ...», «រកព័ត៌មាន Chrome ហើយសង្ខេបដាក់ Word») ឬបន្តការងារមុន («បន្តធ្វើទៀត», «បន្ថែម ៣ ជួរទៀត», «ដូរចំណងជើងជា...») ឬឆាត Telegram -> ដាក់ `desktop_task` ហើយសរសេរ `normalized_goal` ឱ្យច្បាស់លាស់ពេញលេញ។\n"
        f"{hint_line}"
    )

    audio_b64 = base64.b64encode(audio_bytes).decode("ascii")
    parts = [
        {"inlineData": {"mimeType": (mime_type or "audio/ogg").split(";")[0].strip(), "data": audio_b64}},
        {"text": prompt},
    ]

    last_err = ""
    for model_name in ordered_models[:5]:
        is_lite = _mc.is_lite_model(model_name)
        gen_cfg: Dict[str, Any] = {
            "temperature": 0.0,
            "maxOutputTokens": 600,
            "responseMimeType": "application/json",
        }
        if not is_lite:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}

        payload = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": gen_cfg,
        }
        for api_key in healthy_keys[:3]:
            for url in _gemini_generate_urls(model_name, api_key):
                try:
                    cur_payload = json.loads(json.dumps(payload))
                    resp = requests.post(
                        url,
                        headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": api_key},
                        json=cur_payload,
                        timeout=(3.5, 10.0),
                    )
                    if resp.status_code == 400 and "thinkingConfig" in cur_payload.get("generationConfig", {}):
                        cur_payload["generationConfig"].pop("thinkingConfig", None)
                        resp = requests.post(
                            url,
                            headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": api_key},
                            json=cur_payload,
                            timeout=(3.5, 9.0),
                        )
                    if resp.status_code == 404 and api_key.startswith("AQ."):
                        last_err = f"{model_name}:Vertex404"
                        continue
                    if resp.status_code != 200:
                        last_err = f"{model_name}:HTTP{resp.status_code}"
                        _gkm.report_key_error(api_key, status_code=resp.status_code, error_text=(resp.text or "")[:120])
                        if resp.status_code not in (429, 400, 403):
                            break
                        continue

                    data = resp.json() or {}
                    txt_parts: List[str] = []
                    for cand in data.get("candidates") or []:
                        for p in ((cand.get("content") or {}).get("parts") or []):
                            if isinstance(p, dict) and p.get("text") and not p.get("thought"):
                                txt_parts.append(str(p["text"]))
                    joined = "\n".join(txt_parts).strip()
                    parsed = _extract_json_dict(joined)
                    if parsed and (parsed.get("heard_text") or parsed.get("normalized_goal") or parsed.get("raw_transcript")):
                        raw_tr = str(parsed.get("raw_transcript") or parsed.get("heard_text") or text_hint or "").strip()
                        heard = str(parsed.get("heard_text") or raw_tr).strip()
                        goal = str(parsed.get("normalized_goal") or parsed.get("corrected_goal") or heard).strip()
                        conf = str(parsed.get("confidence") or "high").strip().lower()
                        itype = "quick_action" if str(parsed.get("intent_type") or "") == "quick_action" else "desktop_task"
                        qact = str(parsed.get("quick_action") or "").strip()
                        qparams = parsed.get("quick_params") if isinstance(parsed.get("quick_params"), dict) else {}
                        return True, {
                            "raw_transcript": raw_tr,
                            "heard_text": heard,
                            "confidence": conf,
                            "intent_type": itype if qact else "desktop_task",
                            "normalized_goal": goal,
                            "quick_action": qact,
                            "quick_params": qparams,
                            "model_used": model_name,
                        }, ""
                    last_err = f"{model_name}:InvalidJSON"
                except Exception as exc:
                    last_err = f"{model_name}:{type(exc).__name__}"

    return False, {}, last_err or "មិនអាចវិភាគសារសំឡេងបានទេ"


# ---------------------------------------------------------------------------
# Telegram Command, Voice Note & Callback Dispatchers
# ---------------------------------------------------------------------------

def _sticky_on_markup() -> Dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "🔴 បិទ PC Mode", "callback_data": "pc_act:mode_off:self"},
                {"text": "📊 /pc_status", "callback_data": "pc_act:status:self"},
            ]
        ]
    }


def _sticky_task_markup(online: bool) -> Dict[str, Any]:
    if online:
        return {"inline_keyboard": [[{"text": "🔴 បិទ PC Mode", "callback_data": "pc_act:mode_off:self"}]]}
    return {
        "inline_keyboard": [
            [
                {"text": "🔴 បិទ PC Mode", "callback_data": "pc_act:mode_off:self"},
                {"text": "🔄 ឆែក /pc_status", "callback_data": "pc_act:status:self"},
            ]
        ]
    }


_PC_EXIT_PHRASES = (
    "បិទ pc mode",
    "បិទ pc",
    "បិទpc",
    "បិទការបញ្ជាកុំព្យូទ័រ",
    "បិទបញ្ជាកុំព្យូទ័រ",
    "ឈប់បញ្ជាកុំព្យូទ័រ",
    "ត្រឡប់ទៅ bot ធម្មតា",
    "ត្រលប់ទៅ bot ធម្មតា",
    "ត្រឡប់ទៅបតធម្មតា",
    "exit pc",
    "pc off",
    "turn off pc",
    "turn off pc mode",
    "stop pc mode",
)


def is_pc_exit_phrase(text: str) -> bool:
    """Checks natural Khmer/English phrases requesting to exit Sticky PC Mode."""
    low = " ".join(str(text or "").strip().lower().split())
    if not low:
        return False
    return low in _PC_EXIT_PHRASES or any(p in low for p in _PC_EXIT_PHRASES)


def _effective_owner_id(user_id: Any = None, chat_id: int = 0) -> str:
    eff = user_id if user_id is not None else chat_id
    return str(eff).strip()


def _handle_pc_mode_on_cmd(bot: Any, chat_id: int, message_id: Optional[int], user_id: Any = None) -> None:
    import pc_queue_adapter as _pq

    eff_uid = _effective_owner_id(user_id, chat_id)
    _pq.set_pc_mode(eff_uid, True, meta={"chat_id": int(chat_id)})
    bot.send_message(
        chat_id,
        "💻 <b>បានបើក PC Mode ជាប់ហើយ</b> — ផ្ញើសារអក្សរ ឬសំឡេងផ្ទាល់បានភ្លាម (មិនបាច់ Reply <code>/pc</code> ទៀតទេ)\n\n"
        "• ឧទាហរណ៍៖ <code>បើក Chrome រួចស្វែងរក...</code>, <code>សរសេរអត្ថបទ Word អំពី...</code>\n"
        "• <code>/pc_stop</code> — បញ្ឈប់តែការងារកំពុងរត់ (PC Mode នៅបើកដដែល)\n"
        "• <code>/pc_off</code> ឬ <code>បិទ pc mode</code> — ត្រឡប់ទៅ Bot ធម្មតាវិញ",
        reply_to_message_id=message_id,
        reply_markup=_sticky_on_markup(),
        parse_mode="HTML",
    )


def _handle_pc_mode_off_cmd(bot: Any, chat_id: int, message_id: Optional[int], user_id: Any = None) -> None:
    import pc_queue_adapter as _pq

    eff_uid = _effective_owner_id(user_id, chat_id)
    _pq.set_pc_mode(eff_uid, False, meta={"chat_id": int(chat_id)})
    bot.send_message(
        chat_id,
        "✅ <b>បានបិទ PC Mode</b> — ត្រឡប់ទៅ Telegram Bot ធម្មតាវិញហើយ",
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )


def _handle_pc_status_cmd(bot: Any, chat_id: int, message_id: Optional[int], user_id: Any = None) -> None:
    import pc_queue_adapter as _pq
    snap = _pq.get_status_snapshot()
    eff_uid = _effective_owner_id(user_id, chat_id)
    mode_rec = _pq.get_pc_mode(eff_uid)
    sticky_on = bool(mode_rec.get("enabled"))
    sticky_lbl = "🟢 <b>ON (ចាប់សារផ្ទាល់)</b>" if sticky_on else "⚪ <b>OFF (Bot ធម្មតា)</b>"

    online_lbl = "🟢 <b>Online</b>" if snap["online"] else "🔴 <b>Offline</b>"
    age_txt = f" ({snap['heartbeat_age_sec']}s មុន)" if snap["heartbeat_age_sec"] is not None else " (មិនទាន់ភ្ជាប់)"
    paused_lbl = "⏸️ បានផ្អាក (/pc_pause)" if snap["paused"] else "▶️ កំពុងបើកទទួលបញ្ជា"
    dry_lbl = "🧪 DRY-RUN" if snap["dry_run"] else "🖥️ LIVE CONTROL"
    active_txt = (
        f"<code>{_html.escape(snap['active_task_id'])}</code> (ជំហាន {snap['current_step']}/{snap['max_steps']}: {_html.escape(snap['step_summary'] or '...')})"
        if snap["active_task_id"]
        else "គ្មាន"
    )
    poll_mode_txt = f"{snap['recommended_poll_sec']:.1f}s ({'Active' if snap['recommended_poll_sec'] < 1.0 else 'Idle Fast-Save'})"
    res_txt = f"{snap['screen_w']}x{snap['screen_h']}" if snap["screen_w"] and snap["screen_h"] else "N/A"
    auto_send_val = snap.get("auto_send_telegram")
    auto_send_lbl = "⚙️ តាម `.env` (Default: ON)" if auto_send_val is None else ("⚡ ON (ផ្ញើភ្លាម)" if auto_send_val else "🔒 OFF (សុំបញ្ជាក់)")

    msg = (
        "💻 <b>ស្ថានភាព PC Agent (/pc_status)</b>\n\n"
        f"• Sticky PC Mode៖ {sticky_lbl}\n"
        f"• ការតភ្ជាប់៖ {online_lbl}{age_txt}\n"
        f"• ម៉ាស៊ីន៖ <code>{_html.escape(snap['host'] or 'Unknown')}</code> ({res_txt} • {dry_lbl})\n"
        f"• ការទទួលបញ្ជា៖ {paused_lbl}\n"
        f"• Auto-Send Telegram៖ {auto_send_lbl}\n"
        f"• ការងារកំពុងធ្វើ៖ {active_txt}\n"
        f"• ការងាររង់ចាំក្នុង Queue៖ <b>{snap['pending_count']}</b>\n"
        f"• Adaptive Poll៖ <code>{poll_mode_txt}</code> | Backend: <code>{_html.escape(snap['backend'])}</code>"
    )
    bot.send_message(
        chat_id,
        msg,
        reply_to_message_id=message_id,
        reply_markup=(_sticky_task_markup(bool(snap["online"])) if sticky_on else None),
        parse_mode="HTML",
    )


def _handle_pc_screen_cmd(bot: Any, chat_id: int, message_id: Optional[int], user_id: Any = None) -> None:
    import pc_queue_adapter as _pq
    enq = _pq.enqueue_pc_task(
        goal="ថតអេក្រង់កុំព្យូទ័របច្ចុប្បន្ន",
        chat_id=chat_id,
        user_id=user_id,
        heard_text="/pc_screen",
        intent_type="quick_action",
        quick_action="screenshot",
        quick_params={},
    )
    if not enq.get("ok"):
        bot.send_message(chat_id, f"⚠️ {_html.escape(str(enq.get('error') or 'Queue Busy'))}", reply_to_message_id=message_id, parse_mode="HTML")
        return
    online_note = "" if enq.get("online") else "\n⚠️ <i>ចំណាំ៖ PC Agent កំពុង Offline — ការងារនឹងរត់ភ្លាមពេលបើកភ្នាក់ងារលើ PC។</i>"
    bot.send_message(
        chat_id,
        f"📸 កំពុងស្នើសុំថតអេក្រង់កុំព្យូទ័រ... (Task: <code>{_html.escape(enq['task_id'])}</code>){online_note}",
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )


def _handle_pc_stop_cmd(bot: Any, chat_id: int, message_id: Optional[int]) -> None:
    import pc_queue_adapter as _pq
    res = _pq.trigger_emergency_abort()
    tid = res.get("aborted_task_id") or "គ្មាន"
    clr = int(res.get("cleared_pending") or 0)
    bot.send_message(
        chat_id,
        f"🛑 <b>Emergency Abort (/pc_stop) រួចរាល់!</b>\n"
        f"• បញ្ឈប់ការងារ៖ <code>{_html.escape(str(tid))}</code>\n"
        f"• សម្អាតការងាររង់ចាំ៖ <b>{clr}</b>\n"
        "PC Agent នឹងផ្អាកភ្លាមៗនៅជំហានបន្ទាប់។",
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )


def _execute_pc_command_payload(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    text_arg: str = "",
    voice: Any = None,
    audio: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    user_id: Any = None,
    auto_enable_sticky: bool = True,
    sticky_active: Optional[bool] = None,
) -> None:
    import pc_queue_adapter as _pq

    eff_uid = _effective_owner_id(user_id, chat_id)
    media_obj = voice or audio
    if not media_obj and isinstance(reply_to_msg, dict):
        media_obj = reply_to_msg.get("voice") or reply_to_msg.get("audio")

    clean_hint = (text_arg or "").strip()
    if clean_hint.startswith("/pc"):
        clean_hint = clean_hint.split(None, 1)[1].strip() if len(clean_hint.split(None, 1)) > 1 else ""

    if not media_obj:
        if clean_hint.lower() in ("on", "enable", "start"):
            _handle_pc_mode_on_cmd(bot, chat_id, message_id, user_id=user_id)
            return
        if clean_hint.lower() in ("off", "disable", "stop_mode") or is_pc_exit_phrase(clean_hint):
            _handle_pc_mode_off_cmd(bot, chat_id, message_id, user_id=user_id)
            return
        if not clean_hint:
            _handle_pc_mode_on_cmd(bot, chat_id, message_id, user_id=user_id)
            return

    audio_bytes: Optional[bytes] = None
    mime_type = "audio/ogg"
    if isinstance(media_obj, dict) and media_obj.get("file_id"):
        if hasattr(bot, "send_chat_action"):
            bot.send_chat_action(chat_id, "typing")
        audio_bytes = bot.get_file_bytes(str(media_obj.get("file_id") or ""))
        if not audio_bytes:
            bot.send_message(chat_id, "❌ មិនអាចទាញយកសារសំឡេងបានទេ។ សូមព្យាយាមផ្ញើម្ដងទៀត។", reply_to_message_id=message_id)
            return
        mime_type = str(media_obj.get("mime_type") or ("audio/ogg" if (voice or (reply_to_msg or {}).get("voice")) else "audio/mp3"))

    if auto_enable_sticky:
        _pq.set_pc_mode(eff_uid, True, meta={"chat_id": int(chat_id)})
        sticky_on_now = True
    elif sticky_active is not None:
        sticky_on_now = bool(sticky_active)
    else:
        sticky_on_now = bool(_pq.get_pc_mode(eff_uid).get("enabled"))

    ok, parsed, err = interpret_pc_voice_or_text(
        audio_bytes=audio_bytes,
        mime_type=mime_type,
        text_hint=clean_hint,
    )
    if not ok:
        bot.send_message(
            chat_id,
            f"⚠️ មិនអាចបកប្រែបញ្ជាសំឡេងបានទេ៖ {_html.escape(err[:180])}",
            reply_to_message_id=message_id,
            reply_markup=(_sticky_on_markup() if sticky_on_now else None),
            parse_mode="HTML",
        )
        return

    heard_text = str(parsed.get("heard_text") or clean_hint).strip()
    if audio_bytes and is_pc_exit_phrase(heard_text):
        _handle_pc_mode_off_cmd(bot, chat_id, message_id, user_id=user_id)
        return

    goal = str(parsed.get("normalized_goal") or heard_text).strip()
    intent_type = str(parsed.get("intent_type") or "desktop_task")
    quick_action = str(parsed.get("quick_action") or "")
    quick_params = parsed.get("quick_params") if isinstance(parsed.get("quick_params"), dict) else {}

    enq = _pq.enqueue_pc_task(
        goal=goal,
        chat_id=chat_id,
        user_id=user_id,
        heard_text=heard_text,
        intent_type=intent_type,
        quick_action=quick_action,
        quick_params=quick_params,
    )
    if not enq.get("ok"):
        bot.send_message(
            chat_id,
            f"⏸️ {_html.escape(str(enq.get('error') or 'ផ្អាក'))}",
            reply_to_message_id=message_id,
            reply_markup=(_sticky_on_markup() if sticky_on_now else None),
            parse_mode="HTML",
        )
        return

    is_online = bool(enq.get("online"))
    kind_lbl = f"⚡ Quick Action (<code>{_html.escape(quick_action)}</code>)" if intent_type == "quick_action" else "🖥️ Multi-Step Desktop AI Agent"
    online_note = (
        ""
        if is_online
        else "\n⚠️ <b>PC Agent កំពុង Offline</b> — ការងារត្រូវបានរក្សាទុកក្នុង Queue (បើកភ្នាក់ងារលើ PC ឬចុចខាងក្រោមដើម្បីបិទ PC Mode)។"
    )
    bot.send_message(
        chat_id,
        f"🎙️ <b>ខ្ញុំបានស្ដាប់ឮ៖</b> «{_html.escape(heard_text)}»\n"
        f"• ប្រភេទ៖ {kind_lbl}\n"
        f"• Task ID៖ <code>{_html.escape(enq['task_id'])}</code>\n"
        f"⏳ បានបញ្ជូនទៅកុំព្យូទ័ររួចរាល់!{online_note}",
        reply_to_message_id=message_id,
        reply_markup=(_sticky_task_markup(is_online) if (sticky_on_now or not is_online) else None),
        parse_mode="HTML",
    )


def _handle_pc_continue_cmd(bot: Any, chat_id: int, message_id: Optional[int], user_id: Any = None, raw_arg: str = "") -> None:
    import pc_queue_adapter as _pq

    extra_steps = _pq.CONTINUATION_EXTRA_STEPS
    arg_clean = (raw_arg or "").strip()
    if arg_clean.startswith("/pc_continue"):
        arg_clean = arg_clean.split(None, 1)[1].strip() if len(arg_clean.split(None, 1)) > 1 else ""

    if not arg_clean:
        res = _pq.enqueue_checkpoint_continuation(
            ckpt_id="",
            extra_steps=extra_steps,
            requester_chat_id=chat_id,
            requester_user_id=int(user_id if user_id is not None else chat_id),
        )
        if res.get("ok"):
            online_note = "" if res.get("online") else "\n⚠️ <i>PC Agent កំពុង Offline — ការងារបន្តត្រូវបានរក្សាទុកក្នុង Queue។</i>"
            bot.send_message(
                chat_id,
                f"▶️ <b>កំពុងបន្តការងារពី Checkpoint (+{res['extra_steps']} ជំហាន)!</b>\n"
                f"• គោលដៅ៖ {_html.escape(res['goal'][:220])}\n"
                f"• Task ID៖ <code>{_html.escape(res['task_id'])}</code>{online_note}",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return

    # Fall back to session continuation goal using Working Session State stored on the PC
    goal_txt = arg_clean or "បន្តធ្វើការងារចុងក្រោយដែលកំពុងធ្វើ (Working Session State) រហូតដល់ចប់រួចរាល់"
    enq = _pq.enqueue_pc_task(
        goal=goal_txt,
        chat_id=chat_id,
        user_id=user_id,
        heard_text="/pc_continue " + arg_clean if arg_clean else "/pc_continue",
        intent_type="desktop_task",
        max_steps_override=extra_steps,
    )
    if not enq.get("ok"):
        bot.send_message(chat_id, f"⏸️ {_html.escape(str(enq.get('error') or 'ផ្អាក'))}", reply_to_message_id=message_id, parse_mode="HTML")
        return
    online_note = "" if enq.get("online") else "\n⚠️ <i>PC Agent កំពុង Offline — ការងារបន្តត្រូវបានរក្សាទុកក្នុង Queue។</i>"
    bot.send_message(
        chat_id,
        f"▶️ <b>បានបញ្ជូនបញ្ជាបន្តការងារ (+{extra_steps} ជំហាន)!</b>\n"
        f"• Task ID៖ <code>{_html.escape(enq['task_id'])}</code>{online_note}",
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )


def _handle_pc_autosend_cmd(bot: Any, chat_id: int, message_id: Optional[int], raw_text: str = "") -> None:
    import pc_queue_adapter as _pq

    arg = raw_text.split(None, 1)[1].strip().lower() if len((raw_text or "").split(None, 1)) > 1 else ""
    if arg in ("on", "true", "1", "yes", "enable"):
        _pq.set_pc_auto_send(True)
        bot.send_message(
            chat_id,
            "⚡ <b>បានបើក Auto-Send Telegram (`ON`)!</b>\n"
            "ពេលបញ្ជាផ្ញើសារ Telegram លើកុំព្យូទ័រ AI នឹងវាយសាររួចចុច Enter ផ្ញើភ្លាមៗដោយមិនបាច់ចុចបញ្ជាក់ទេ។\n"
            "<i>(សកម្មភាពគ្រោះថ្នាក់ផ្សេងទៀតដូច Delete / Run Command / Shutdown នៅតែសុំបញ្ជាក់ដដែល)</i>",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return
    if arg in ("off", "false", "0", "no", "disable"):
        _pq.set_pc_auto_send(False)
        bot.send_message(
            chat_id,
            "🔒 <b>បានបិទ Auto-Send Telegram (`OFF`)!</b>\n"
            "AI នឹងផ្ញើរូបថតអេក្រង់សុំការអនុញ្ញាតពីអ្នកមុនពេលចុច Enter ផ្ញើសារ Telegram រាល់ដង។",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return

    snap = _pq.get_status_snapshot()
    cur = snap.get("auto_send_telegram")
    cur_txt = "តាម `.env` (Default)" if cur is None else ("⚡ ON" if cur else "🔒 OFF")
    bot.send_message(
        chat_id,
        f"⚙️ <b>ស្ថានភាព Auto-Send Telegram៖</b> {cur_txt}\n\n"
        "របៀបប្រើ៖\n"
        "• <code>/pc_autosend on</code> — បើកផ្ញើសារ Telegram ស្វ័យប្រវត្តិ\n"
        "• <code>/pc_autosend off</code> — សុំបញ្ជាក់មុនផ្ញើសារ Telegram",
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )


def _handle_pc_apps_cmd(bot: Any, chat_id: int, message_id: Optional[int], raw_text: str = "") -> None:
    import pc_queue_adapter as _pq

    snap = _pq.get_status_snapshot()
    apps = list(snap.get("installed_apps_summary") or [])
    arg = raw_text.split(None, 1)[1].strip().lower() if len((raw_text or "").split(None, 1)) > 1 else ""
    if arg:
        apps = [a for a in apps if arg in a.lower()]

    if not apps:
        bot.send_message(
            chat_id,
            "📱 <b>មិនទាន់មានបញ្ជីកម្មវិធីពីកុំព្យូទ័រទេ</b>\n"
            "សូមប្រាកដថា PC Agent កំពុងរត់ ឬវាយ <code>/pc_apps_refresh</code> ដើម្បីឱ្យ PC Agent ស្កេនឡើងវិញ។",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return

    preview = apps[:60]
    bullet_lines = ", ".join(f"<code>{_html.escape(a)}</code>" for a in preview)
    more_note = f"\n<i>... និង {len(apps) - len(preview)} កម្មវិធីទៀត</i>" if len(apps) > len(preview) else ""
    filter_note = f" (ស្វែងរក៖ <code>{_html.escape(arg)}</code>)" if arg else ""
    bot.send_message(
        chat_id,
        f"💻 <b>កម្មវិធីដែល PC Agent ស្គាល់ ({len(apps)}{filter_note})៖</b>\n\n"
        f"{bullet_lines}{more_note}\n\n"
        "🔄 វាយ <code>/pc_apps_refresh</code> ដើម្បីស្កេនឡើងវិញ",
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )


def _handle_pc_apps_refresh_cmd(bot: Any, chat_id: int, message_id: Optional[int], user_id: Any = None) -> None:
    import pc_queue_adapter as _pq

    enq = _pq.enqueue_pc_task(
        goal="ស្កេនបញ្ជីកម្មវិធីដែលបានដំឡើងលើ Windows PC ឡើងវិញ",
        chat_id=chat_id,
        user_id=user_id,
        heard_text="/pc_apps_refresh",
        intent_type="quick_action",
        quick_action="refresh_apps_catalog",
        quick_params={},
    )
    if not enq.get("ok"):
        bot.send_message(chat_id, f"⚠️ {_html.escape(str(enq.get('error') or 'Queue Busy'))}", reply_to_message_id=message_id, parse_mode="HTML")
        return
    bot.send_message(
        chat_id,
        f"🔄 កំពុងឱ្យ PC Agent ស្កេនកម្មវិធីទាំងអស់លើម៉ាស៊ីនឡើងវិញ... (Task: <code>{_html.escape(enq['task_id'])}</code>)",
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )


def dispatch_pc_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    voice: Any = None,
    audio: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    user_id: Any = None,
    **kwargs: Any,
) -> bool:
    """Routes `/pc`, `/pc_screen`, `/pc_status`, `/pc_stop`, `/pc_pause`, `/pc_resume`, `/pc_continue`, `/pc_autosend`, `/pc_apps`, `/pc_apps_refresh`."""
    if not is_pc_owner(user_id=user_id, chat_id=chat_id):
        _reject_non_owner(bot, chat_id, message_id, user_id=user_id)
        return True

    first_tok = ((raw_text or "").strip().split()[0].lower().split("@", 1)[0]) if (raw_text or "").strip() else "/pc"

    if first_tok == "/pc_apps":
        _handle_pc_apps_cmd(bot, chat_id, message_id, raw_text=raw_text)
        return True
    if first_tok == "/pc_apps_refresh":
        _handle_pc_apps_refresh_cmd(bot, chat_id, message_id, user_id=user_id)
        return True

    if first_tok == "/pc_status":
        _handle_pc_status_cmd(bot, chat_id, message_id, user_id=user_id)
        return True
    if first_tok in ("/pc_off", "/exit_pc"):
        _handle_pc_mode_off_cmd(bot, chat_id, message_id, user_id=user_id)
        return True
    if first_tok == "/pc_screen":
        _handle_pc_screen_cmd(bot, chat_id, message_id, user_id=user_id)
        return True
    if first_tok == "/pc_stop":
        _handle_pc_stop_cmd(bot, chat_id, message_id)
        return True
    if first_tok == "/pc_continue":
        _handle_pc_continue_cmd(bot, chat_id, message_id, user_id=user_id, raw_arg=raw_text)
        return True
    if first_tok == "/pc_autosend":
        _handle_pc_autosend_cmd(bot, chat_id, message_id, raw_text=raw_text)
        return True
    if first_tok == "/pc_pause":
        import pc_queue_adapter as _pq
        _pq.set_pc_paused(True)
        bot.send_message(chat_id, "⏸️ បានផ្អាកការទទួលបញ្ជាពីចម្ងាយ (`/pc_resume` ដើម្បីបើកវិញ)។", reply_to_message_id=message_id)
        return True
    if first_tok == "/pc_resume":
        import pc_queue_adapter as _pq
        _pq.set_pc_paused(False)
        bot.send_message(chat_id, "▶️ បានបើកការទទួលបញ្ជាពីចម្ងាយ (`/pc`) ឡើងវិញហើយ!", reply_to_message_id=message_id)
        return True

    _execute_pc_command_payload(
        bot,
        chat_id=chat_id,
        message_id=message_id,
        text_arg=raw_text,
        voice=voice,
        audio=audio,
        reply_to_msg=reply_to_msg,
        user_id=user_id,
    )
    return True


def try_dispatch_sticky_pc_message(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    text: str = "",
    caption: str = "",
    voice: Any = None,
    audio: Any = None,
    photo: Any = None,
    document: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    user_id: Any = None,
) -> bool:
    """
    Intercepts plain Text and Voice/Audio messages ONLY for `PC_OWNER_TELEGRAM_ID`
    while persistent Sticky PC Mode (`pc_mode:{owner_id}`) is enabled in Upstash Redis.
    Slash commands, photos, documents, and non-owners are untouched (returns False).
    """
    if photo or document:
        return False
    raw_txt = (text or "").strip()
    if (raw_txt or caption or "").strip().startswith("/"):
        return False
    if not (raw_txt or caption or voice or audio):
        return False
    if not is_pc_owner(user_id=user_id, chat_id=chat_id):
        return False

    import pc_queue_adapter as _pq
    eff_uid = _effective_owner_id(user_id, chat_id)
    mode_rec = _pq.get_pc_mode(eff_uid)
    if not mode_rec.get("enabled"):
        return False

    if raw_txt and is_pc_exit_phrase(raw_txt):
        _handle_pc_mode_off_cmd(bot, chat_id, message_id, user_id=user_id)
        return True

    _execute_pc_command_payload(
        bot,
        chat_id=chat_id,
        message_id=message_id,
        text_arg=raw_txt or caption,
        voice=voice,
        audio=audio,
        reply_to_msg=reply_to_msg,
        user_id=user_id,
        auto_enable_sticky=False,
        sticky_active=True,
    )
    return True


def dispatch_pc_voice_message(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    caption: str = "",
    voice: Any = None,
    audio: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    user_id: Any = None,
) -> bool:
    """
    Captures Voice/Audio messages tagged with `/pc` caption or replying to `/pc` ForceReply.
    Normal uncaptioned voice notes return False so normal Gemini Live Voice Chat stays untouched.
    """
    cap = (caption or "").strip()
    cap_cmd = cap.split()[0].lower().split("@", 1)[0] if cap.startswith("/") else ""
    is_pc_cap = cap_cmd in ("/pc", "/pc_screen", "/pc_status", "/pc_stop", "/pc_pause", "/pc_resume", "/pc_continue", "/pc_autosend", "/pc_apps", "/pc_apps_refresh", "/pc_off", "/exit_pc")
    if not is_pc_cap and not is_pc_force_reply(reply_to_msg):
        return False

    return dispatch_pc_command(
        bot,
        chat_id=chat_id,
        message_id=message_id,
        raw_text=cap or "/pc",
        voice=voice,
        audio=audio,
        reply_to_msg=reply_to_msg,
        user_id=user_id,
    )


def handle_pc_callback(
    bot: Any,
    cq_id: str,
    data: str,
    chat_id: int,
    message_id: Optional[int],
    user_id: Any = None,
) -> bool:
    """Handles `pc_act:allow:<confirm_id>` and `pc_act:deny:<confirm_id>` strictly for PC Owner."""
    if not (data or "").startswith("pc_act:"):
        return False

    if not is_pc_owner(user_id=user_id, chat_id=chat_id):
        if hasattr(bot, "answer_callback_query"):
            bot.answer_callback_query(cq_id, text="⛔ សម្រាប់តែម្ចាស់កុំព្យូទ័រប៉ុណ្ណោះ!", show_alert=True)
        return True

    parts = data.split(":", 2)
    if len(parts) < 3:
        if hasattr(bot, "answer_callback_query"):
            bot.answer_callback_query(cq_id, text="⚠️ ទិន្នន័យប៊ូតុងមិនត្រឹមត្រូវ")
        return True

    action_kw = parts[1].strip().lower()
    target_id = parts[2].strip()

    import pc_queue_adapter as _pq
    if action_kw == "mode_off":
        eff_uid = _effective_owner_id(user_id, chat_id)
        _pq.set_pc_mode(eff_uid, False, meta={"chat_id": int(chat_id)})
        if hasattr(bot, "answer_callback_query"):
            bot.answer_callback_query(cq_id, text="✅ បានបិទ PC Mode — ត្រឡប់ទៅ Bot ធម្មតា")
        off_txt = "✅ <b>បានបិទ PC Mode</b> — ត្រឡប់ទៅ Telegram Bot ធម្មតាវិញហើយ"
        if message_id:
            try:
                if hasattr(bot, "edit_message_text"):
                    bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=off_txt, parse_mode="HTML")
                    return True
            except Exception:
                pass
        bot.send_message(chat_id, off_txt, parse_mode="HTML")
        return True

    if action_kw == "status":
        if hasattr(bot, "answer_callback_query"):
            bot.answer_callback_query(cq_id, text="📊 កំពុងពិនិត្យ /pc_status...")
        _handle_pc_status_cmd(bot, chat_id, message_id, user_id=user_id)
        return True

    if action_kw == "continue":
        cont_res = _pq.enqueue_checkpoint_continuation(
            ckpt_id=target_id,
            extra_steps=_pq.CONTINUATION_EXTRA_STEPS,
            requester_chat_id=chat_id,
            requester_user_id=int(user_id if user_id is not None else chat_id),
        )
        if not cont_res.get("ok"):
            err_txt = str(cont_res.get("error") or "មិនអាចបន្តការងារបានទេ")
            if hasattr(bot, "answer_callback_query"):
                bot.answer_callback_query(cq_id, text=f"⚠️ {err_txt[:150]}")
            return True
        if hasattr(bot, "answer_callback_query"):
            bot.answer_callback_query(cq_id, text=f"▶️ កំពុងបន្តការងារ (+{cont_res['extra_steps']} ជំហាន)!")
        if message_id:
            done_txt = (
                f"▶️ <b>បានបន្តការងារ (+{cont_res['extra_steps']} ជំហាន) រួចរាល់!</b>\n"
                f"• Task ID៖ <code>{_html.escape(cont_res['task_id'])}</code>"
            )
            try:
                if hasattr(bot, "edit_message_caption"):
                    bot.edit_message_caption(chat_id=chat_id, message_id=message_id, caption=done_txt, parse_mode="HTML")
                elif hasattr(bot, "edit_message_text"):
                    bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=done_txt, parse_mode="HTML")
            except Exception:
                pass
        return True

    if action_kw == "stop_ckpt":
        _pq.stop_checkpoint(target_id)
        if hasattr(bot, "answer_callback_query"):
            bot.answer_callback_query(cq_id, text="⏹ បានបញ្ឈប់ការងារត្រឹមនេះ!")
        if message_id:
            stop_txt = "⏹ <b>បានបញ្ឈប់ការងារត្រឹមនេះតាមសំណើរបស់ម្ចាស់ម៉ាស៊ីន។</b>"
            try:
                if hasattr(bot, "edit_message_caption"):
                    bot.edit_message_caption(chat_id=chat_id, message_id=message_id, caption=stop_txt, parse_mode="HTML")
                elif hasattr(bot, "edit_message_text"):
                    bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=stop_txt, parse_mode="HTML")
            except Exception:
                pass
        return True

    confirm_id = target_id
    allow = action_kw in ("allow", "yes", "approve")

    res = _pq.resolve_confirmation(confirm_id, allow=allow)
    if not res.get("ok"):
        err_txt = str(res.get("error") or "ផុតកំណត់ហើយ (Default: Deny)")
        if hasattr(bot, "answer_callback_query"):
            bot.answer_callback_query(cq_id, text=f"⏰ {err_txt[:150]}")
        return True

    if allow:
        if hasattr(bot, "answer_callback_query"):
            bot.answer_callback_query(cq_id, text="✅ បានអនុញ្ញាត — កំពុងបន្តអនុវត្ត!")
        if message_id and hasattr(bot, "edit_message_text"):
            try:
                bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=f"✅ <b>បានអនុញ្ញាតជំហាននេះហើយ!</b> (<code>{_html.escape(confirm_id)}</code>)\n⏳ PC Agent កំពុងបន្តអនុវត្ត...",
                    parse_mode="HTML",
                )
            except Exception:
                pass
    else:
        if hasattr(bot, "answer_callback_query"):
            bot.answer_callback_query(cq_id, text="❌ បានបោះបង់ការងារ!")
        if message_id and hasattr(bot, "edit_message_text"):
            try:
                bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=f"❌ <b>បានបោះបង់ការងារដោយម្ចាស់ម៉ាស៊ីន!</b> (<code>{_html.escape(confirm_id)}</code>)",
                    parse_mode="HTML",
                )
            except Exception:
                pass
    return True


# ---------------------------------------------------------------------------
# Vercel Serverless HTTP API Handlers (`/api/pc/*` with HMAC-SHA256 Auth)
# ---------------------------------------------------------------------------

_CANONICAL_PC_API_PATHS: Dict[str, str] = {
    "pc-poll": "/api/pc/poll",
    "pc-task-state": "/api/pc/task_state",
    "pc-result": "/api/pc/result",
    "pc-heartbeat": "/api/pc/heartbeat",
    "pc-request-confirm": "/api/pc/request_confirm",
}


def _resolve_pc_canonical_path(route_name: str, raw_path: str) -> str:
    """
    Maps rewritten Vercel paths (`/api/index?route=pc-heartbeat`) back to the canonical
    public path (`/api/pc/heartbeat`) used when PC Agent computes its HMAC-SHA256 signature.
    """
    canonical = _CANONICAL_PC_API_PATHS.get(route_name)
    if canonical:
        return canonical
    return raw_path or "/"


def handle_pc_api_get(route_name: str, headers: Any, path: str, query_params: Dict[str, List[str]]) -> Tuple[int, Dict[str, Any]]:
    import pc_queue_adapter as _pq
    verify_path = _resolve_pc_canonical_path(route_name, path)
    ok_auth, reason = _pq.verify_hmac_request(headers, method="GET", path=verify_path, body_bytes=b"")
    if not ok_auth:
        return 401, {"ok": False, "error": reason}

    if route_name == "pc-poll":
        return 200, _pq.poll_next_task()
    if route_name == "pc-task-state":
        tid = (query_params.get("task_id") or [""])[0]
        cid = (query_params.get("confirm_id") or [""])[0]
        return 200, _pq.get_task_and_confirm_state(task_id=tid, confirm_id=cid)
    return 404, {"ok": False, "error": f"Unknown PC GET route: {route_name}"}


def handle_pc_api_post(route_name: str, headers: Any, path: str, raw_body: bytes) -> Tuple[int, Dict[str, Any]]:
    import pc_queue_adapter as _pq
    verify_path = _resolve_pc_canonical_path(route_name, path)
    ok_auth, reason = _pq.verify_hmac_request(headers, method="POST", path=verify_path, body_bytes=raw_body)
    if not ok_auth:
        return 401, {"ok": False, "error": reason}

    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        if not isinstance(payload, dict):
            payload = {}
    except Exception:
        return 400, {"ok": False, "error": "Invalid JSON body"}

    if route_name == "pc-result":
        return 200, _pq.record_task_result(payload)
    if route_name == "pc-heartbeat":
        return 200, _pq.record_heartbeat(payload)
    if route_name == "pc-request-confirm":
        return 200, _pq.create_confirmation_request(
            task_id=str(payload.get("task_id") or ""),
            action=str(payload.get("action") or ""),
            reason=str(payload.get("reason") or ""),
            ttl_sec=int(payload.get("ttl_sec") or _pq.CONFIRM_TTL_SEC),
        )
    return 404, {"ok": False, "error": f"Unknown PC POST route: {route_name}"}
