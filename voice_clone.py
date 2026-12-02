"""
Isolated Telegram Voice Cloning Module (`/setvoice`, `/voices`, `/say`, `/clone`)
File: voice_clone.py

All Voice Cloning command handlers, callback handlers, and pending sample checks
are isolated in this module and invoked from `bot_core.py` inside `try...except`
blocks so Voice Cloning can never interfere with regular chat, voice replies,
or any core bot command.
"""

import os
import re
import sys
import html
import importlib
from typing import Any, Dict, List, Optional, Tuple


def _svc():
    """Lazily imports `voice_clone_service` only when Voice Cloning is actually used."""
    return importlib.import_module("voice_clone_service")


def _svc_fn(name: str) -> Any:
    """Resolves helper from `bot_core` overrides (if patched) or live `voice_clone_service` attribute."""
    bc = sys.modules.get("bot_core")
    if bc is not None and name in bc.__dict__:
        return bc.__dict__[name]
    return getattr(_svc(), name)


def __getattr__(name: str) -> Any:
    """PEP 562 lazy re-exports from `voice_clone_service`."""
    if name in {
        "VoiceCloneStore",
        "has_pending_voice_fast",
        "analyze_voice_sample_with_gemini",
        "extract_audio_duration_seconds",
        "maybe_transcode_to_ogg_opus",
        "register_voice_elevenlabs",
        "synthesize_cloned_voice",
        "clear_voice_clone_cache",
    }:
        return getattr(_svc(), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def get_voice_clone_store(bot: Any) -> Any:
    """Returns or lazily initializes `bot._voice_clone_store`."""
    if getattr(bot, "_voice_clone_store", None) is None:
        bot._voice_clone_store = _svc_fn("VoiceCloneStore")()
    return bot._voice_clone_store


def extract_audio_media(msg_obj: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Extracts voice/audio/audio-document descriptor from a Telegram message dict."""
    if not isinstance(msg_obj, dict):
        return None
    v = msg_obj.get("voice")
    if isinstance(v, dict) and v.get("file_id"):
        return {
            "file_id": v["file_id"],
            "mime_type": v.get("mime_type") or "audio/ogg",
            "filename": "voice.ogg",
            "duration": int(v.get("duration") or 0),
        }
    a = msg_obj.get("audio")
    if isinstance(a, dict) and a.get("file_id"):
        return {
            "file_id": a["file_id"],
            "mime_type": a.get("mime_type") or "audio/mpeg",
            "filename": a.get("file_name") or "sample.mp3",
            "duration": int(a.get("duration") or 0),
        }
    doc = msg_obj.get("document")
    if isinstance(doc, dict) and doc.get("file_id"):
        fname = (doc.get("file_name") or "").strip()
        ext = os.path.splitext(fname)[1].lower()
        mtype = (doc.get("mime_type") or "").lower()
        if ext in (".mp3", ".ogg", ".oga", ".wav", ".m4a", ".aac", ".opus") or mtype.startswith("audio/"):
            return {
                "file_id": doc["file_id"],
                "mime_type": mtype or "audio/ogg",
                "filename": fname or "sample.ogg",
                "duration": 0,
            }
    return None


def complete_voice_registration(
    bot: Any,
    chat_id: int,
    message_id: int,
    voice_name: str,
    media: Dict[str, Any]
) -> None:
    """Persists voice sample metadata (plus ElevenLabs voice_id when API key exists) and sets active."""
    bot.send_chat_action(chat_id, "typing")
    clean_name = (voice_name or "").strip()[:60] or "MyVoice"
    file_id = media["file_id"]
    mime_type = media.get("mime_type") or "audio/ogg"
    filename = media.get("filename") or "voice.ogg"
    duration = int(media.get("duration") or 0)

    el_key = (os.environ.get("ELEVENLABS_API_KEY") or "").strip()
    el_voice_id = ""
    el_note = ""
    speaker_gender = ""
    ref_text = ""

    sample_bytes = bot.get_file_bytes(file_id)
    if sample_bytes:
        try:
            sample_meta = _svc_fn("analyze_voice_sample_with_gemini")(
                sample_bytes,
                filename=filename,
                mime_type=mime_type,
            )
            speaker_gender = (sample_meta.get("speaker_gender") or "").strip().lower()
            ref_text = (sample_meta.get("ref_text") or "").strip()
        except Exception:
            pass

    if el_key:
        if sample_bytes:
            el_vid, el_err = _svc_fn("register_voice_elevenlabs")(
                voice_name=clean_name,
                audio_bytes=sample_bytes,
                filename=filename,
                mime_type=mime_type,
                api_key=el_key,
            )
            if el_vid:
                el_voice_id = el_vid
                el_note = f"\n⚡ <b>ElevenLabs Voice ID:</b> <code>{html.escape(el_vid)}</code>"
            elif el_err:
                el_note = "\nℹ️ <i>បានរក្សាទុកជា Telegram Sample (ElevenLabs បណ្ដោះអាសន្នរវល់)</i>"
    else:
        el_note = "\n🌐 <b>របៀបប្រើប្រាស់៖</b> Chatterbox / F5-TTS Free Cloud (ឬដាក់ <code>ELEVENLABS_API_KEY</code>)"

    gender_note = ""
    if speaker_gender == "male":
        gender_note = "\n👤 <b>ភេទសំឡេងគំរូ៖</b> ប្រុស (ស្វ័យប្រវត្តិ)"
    elif speaker_gender == "female":
        gender_note = "\n👩 <b>ភេទសំឡេងគំរូ៖</b> ស្រី (ស្វ័យប្រវត្តិ)"

    dur_note = ""
    if duration and duration < 4:
        dur_note = f"\n⚠️ <i>សំឡេងគំរូខ្លីបន្តិច ({duration}s) — ណែនាំ ៥ ទៅ ២០ វិនាទីដើម្បីឱ្យដូចសំឡេងដើម ១០០%!</i>"

    store = get_voice_clone_store(bot)
    store.save_voice(
        chat_id=chat_id,
        voice_name=clean_name,
        telegram_file_id=file_id,
        mime_type=mime_type,
        filename=filename,
        duration=duration,
        elevenlabs_voice_id=el_voice_id,
        speaker_gender=speaker_gender,
        ref_text=ref_text,
    )

    bot.send_message(
        chat_id,
        (
            f"🎙️ <b>បានរក្សាទុកសំឡេងគំរូ «{html.escape(clean_name)}» និងដាក់ឱ្យប្រើភ្លាមៗ!</b>\n"
            f"🆔 <b>File ID:</b> <code>{html.escape(file_id[:28])}...</code>"
            f"{gender_note}{el_note}{dur_note}\n\n"
            f"👉 <i>សាកល្បងឥឡូវ៖</i> <code>/say Hello everyone, how are you today?</code>\n"
            f"📋 <i>មើលបញ្ជីសំឡេងទាំងអស់៖</i> /voices"
        ),
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )


def handle_setvoice_command(
    bot: Any,
    chat_id: int,
    message_id: int,
    raw_text: str = "",
    reply_to_msg: Optional[Dict[str, Any]] = None,
    attached_media: Optional[Dict[str, Any]] = None
) -> None:
    """Handles `/setvoice <voice_name>` (both reply-to-voice and send-name-then-voice flows)."""
    voice_name = re.sub(r'^/setvoice(?:@\w+)?\s*', '', (raw_text or '').strip(), flags=re.IGNORECASE).strip()
    media = attached_media or extract_audio_media(reply_to_msg)

    store = get_voice_clone_store(bot)
    if media:
        if not voice_name:
            prof = store.get_profile(chat_id)
            voice_name = f"សំឡេងទី {len(prof.get('voices') or []) + 1}"
        complete_voice_registration(bot, chat_id, message_id, voice_name, media)
        return

    if not voice_name:
        bot.send_message(
            chat_id,
            "🎙️ <b>របៀបរក្សាទុកសំឡេងគំរូសម្រាប់ Voice Cloning (/setvoice)៖</b>\n\n"
            "១. <b>Reply លើសារសំឡេង ឬឯកសារ (.mp3/.ogg/.wav ៥-២០ វិនាទី)៖</b>\n"
            "   វាយ <code>/setvoice សំឡេងខ្ញុំ</code>\n"
            "២. <b>ឬវាយឈ្មោះមុន រួចផ្ញើសំឡេងតាមក្រោយ៖</b>\n"
            "   វាយ <code>/setvoice Dara</code> រួចថត Voice ផ្ញើមក!\n\n"
            "👉 មើលបញ្ជីសំឡេងដែលបានរក្សាទុក៖ /voices\n"
            "👉 បម្លែងអក្សរជាសំឡេង៖ <code>/say Hello, nice to meet you!</code>",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return

    store.set_pending_voice(chat_id, voice_name)
    bot.send_message(
        chat_id,
        (
            f"🎤 <b>រួចរាល់! កំពុងរង់ចាំសំឡេងគំរូសម្រាប់ «{html.escape(voice_name)}»</b>\n\n"
            "សូមផ្ញើ <b>សារសំឡេង (Voice Message)</b> ឬ <b>ឯកសារសំឡេង (.mp3 / .ogg / .wav)</b> "
            "រយៈពេល ៥ ទៅ ២០ វិនាទី មកឥឡូវនេះ!"
        ),
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )


def format_voices_menu(profile: Dict[str, Any]) -> Tuple[str, Optional[Dict[str, Any]]]:
    """Builds HTML text + InlineKeyboardMarkup for `/voices`."""
    voices = profile.get("voices") or []
    active = (profile.get("active_voice") or "").strip()
    if not voices:
        return (
            "🎙️ <b>មិនទាន់មានសំឡេងគំរូក្នុងប្រព័ន្ធទេ</b>\n\n"
            "👉 សូម Reply លើ Voice/Audio (៥-២០ វិនាទី) ដោយវាយ <code>/setvoice ឈ្មោះសំឡេង</code> ជាមុនសិន!",
            None,
        )

    lines = [
        "🎙️ <b>បញ្ជីសំឡេង Clone ដែលបានរក្សាទុក (/voices)</b>",
        f"⭐ <b>កំពុងប្រើ (Active Voice)៖</b> <code>{html.escape(active or voices[-1]['voice_name'])}</code>\n",
    ]
    rows: List[List[Dict[str, str]]] = []
    for idx, v in enumerate(voices, start=1):
        v_id = v.get("voice_id") or str(idx)
        v_name = v.get("voice_name") or f"Voice {idx}"
        is_act = v_name.strip().lower() == active.lower()
        badge = "ElevenLabs ⚡" if v.get("elevenlabs_voice_id") else "Free Cloud 🌐"
        mark = "✅ " if is_act else f"{idx}. "
        lines.append(f"{mark}<b>{html.escape(v_name)}</b> — <i>{badge}</i>")

        short_lbl = v_name if len(v_name) <= 16 else (v_name[:14] + "…")
        sel_text = f"✅ កំពុងប្រើ: {short_lbl}" if is_act else f"✅ ជ្រើសរើស: {short_lbl}"
        rows.append([
            {"text": sel_text, "callback_data": f"vc:use:{v_id}"},
            {"text": "🗑️ លុប", "callback_data": f"vc:del:{v_id}"},
        ])

    lines.append("\n👇 <i>ចុចប៊ូតុងដើម្បីប្ដូរប្រើ ឬលុប រួចវាយ <code>/say &lt;អត្ថបទ&gt;</code> ដើម្បីនិយាយ!</i>")
    return "\n".join(lines), {"inline_keyboard": rows}


def handle_voices_command(bot: Any, chat_id: int, message_id: int) -> None:
    """Displays all saved cloned voices with Inline Keyboard select/delete controls."""
    store = get_voice_clone_store(bot)
    prof = store.get_profile(chat_id)
    txt, markup = format_voices_menu(prof)
    bot.send_message(
        chat_id,
        txt,
        reply_to_message_id=message_id,
        reply_markup=markup,
        parse_mode="HTML",
    )


def handle_say_command(
    bot: Any,
    chat_id: int,
    message_id: int,
    raw_text: str = "",
    reply_to_msg: Optional[Dict[str, Any]] = None
) -> None:
    """Handles `/say <text>` and `/clone <text>` voice cloning TTS synthesis."""
    spoken_text = re.sub(r'^/(?:say|clone)(?:@\w+)?\s*', '', (raw_text or '').strip(), flags=re.IGNORECASE).strip()
    if not spoken_text and isinstance(reply_to_msg, dict):
        spoken_text = (reply_to_msg.get("text") or reply_to_msg.get("caption") or "").strip()

    if not spoken_text:
        bot.send_message(
            chat_id,
            "🗣️ <b>របៀបប្រើ /say ឬ /clone (បម្លែងអក្សរជាសំឡេង Clone)៖</b>\n\n"
            "• វាយ <code>/say Hello! Nice to meet you today.</code>\n"
            "• ឬ Reply លើសារអត្ថបទណាមួយដោយវាយ <code>/say</code>\n\n"
            "📌 <i>ត្រូវកំណត់សំឡេងគំរូជាមុនតាម /setvoice ឬជ្រើសរើសតាម /voices ។</i>",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return

    store = get_voice_clone_store(bot)
    active_voice = store.get_active_voice(chat_id)
    if not active_voice:
        bot.send_message(
            chat_id,
            "⚠️ <b>អ្នកមិនទាន់បានកំណត់សំឡេងគំរូ (Active Voice) នៅឡើយទេ!</b>\n\n"
            "👉 សូមផ្ញើសារសំឡេងគំរូ ៥-២០ វិនាទី ជាមួយពាក្យបញ្ជា <code>/setvoice ឈ្មោះសំឡេង</code> ជាមុនសិន។",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return

    voice_label = active_voice.get("voice_name") or "Cloned Voice"
    bot.send_chat_action(chat_id, "record_voice")
    wait_msg_id = None
    if hasattr(bot, "send_message_with_id"):
        wait_msg_id = bot.send_message_with_id(
            chat_id,
            f"⏳ កំពុងបម្លែងទៅជាសំឡេង «{html.escape(voice_label)}»...",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )

    res = _svc_fn("synthesize_cloned_voice")(
        text=spoken_text,
        voice_entry=active_voice,
        get_file_bytes_fn=bot.get_file_bytes,
        chat_id=chat_id,
        store=store,
    )

    khmer_notice = res.get("khmer_notice") or ""
    if khmer_notice:
        bot.send_message(
            chat_id,
            f"<i>{html.escape(khmer_notice)}</i>",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )

    if not res.get("success") or not res.get("audio_bytes") or len(res["audio_bytes"]) <= 2048:
        if wait_msg_id and hasattr(bot, "delete_message"):
            bot.delete_message(chat_id, wait_msg_id)
        bot.send_message(
            chat_id,
            res.get("error") or "❌ មិនអាចបង្កើតសំឡេង Clone បានទេ (ឯកសារសំឡេងមិនពេញលេញ) សូមសាកល្បងម្ដងទៀត។",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return

    audio_bytes = res["audio_bytes"]
    fname = res.get("filename") or "cloned.wav"
    mtype = res.get("mime_type") or "audio/wav"
    cap = f"🎙️ {voice_label} • {res.get('engine', '')}"[:200]
    dur_sec = max(1, int(_svc_fn("extract_audio_duration_seconds")(audio_bytes) or 1))
    track_title = f"{voice_label} - {spoken_text[:45]}".strip(" -")[:100]

    sent = False
    ogg_opus = _svc_fn("maybe_transcode_to_ogg_opus")(audio_bytes, fname)
    if ogg_opus:
        ogg_dur = max(1, int(_svc_fn("extract_audio_duration_seconds")(ogg_opus) or dur_sec))
        sent = bot.send_voice(
            chat_id,
            ogg_opus,
            caption=cap,
            reply_to_message_id=message_id,
            filename="cloned.ogg",
            mime_type="audio/ogg",
            duration=ogg_dur,
        )
    elif audio_bytes.startswith(b"OggS") and b"OpusHead" in audio_bytes[:96]:
        sent = bot.send_voice(
            chat_id,
            audio_bytes,
            caption=cap,
            reply_to_message_id=message_id,
            filename="cloned.ogg",
            mime_type="audio/ogg",
            duration=dur_sec,
        )

    if not sent:
        sent = bot.send_audio(
            chat_id,
            audio_bytes,
            filename=fname,
            mime_type=mtype,
            caption=cap,
            reply_to_message_id=message_id,
            title=track_title,
            duration=dur_sec,
            performer=voice_label,
        )
    if not sent:
        sent = bot.send_voice(
            chat_id,
            audio_bytes,
            caption=cap,
            reply_to_message_id=message_id,
            filename=fname,
            mime_type=mtype,
            duration=dur_sec,
        )

    if sent and wait_msg_id and hasattr(bot, "delete_message"):
        bot.delete_message(chat_id, wait_msg_id)


def handle_voice_clone_callback(
    bot: Any,
    cq_id: str,
    chat_id: int,
    message_id: Optional[int],
    data: str
) -> bool:
    """Processes `vc:use:<id>` and `vc:del:<id>` InlineKeyboard callbacks."""
    if not data.startswith("vc:"):
        return False
    parts = data.split(":", 2)
    if len(parts) != 3:
        return False

    store = get_voice_clone_store(bot)
    action, v_id = parts[1], parts[2]
    if action == "use":
        chosen = store.select_voice_by_id(chat_id, v_id)
        if chosen:
            bot.answer_callback_query(cq_id, text=f"✅ បានជ្រើសរើស {chosen['voice_name']}")
        else:
            bot.answer_callback_query(cq_id, text="❌ រកមិនឃើញសំឡេងនេះទេ")
    elif action == "del":
        removed = store.delete_voice_by_id(chat_id, v_id)
        if removed:
            bot.answer_callback_query(cq_id, text=f"🗑️ បានលុប {removed['voice_name']}")
        else:
            bot.answer_callback_query(cq_id, text="❌ រកមិនឃើញសំឡេងនេះទេ")
    else:
        return False

    if message_id:
        txt, markup = format_voices_menu(store.get_profile(chat_id))
        bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=txt,
            reply_markup=markup,
            parse_mode="HTML",
        )
    return True


def dispatch_voice_clone_command(
    bot: Any,
    chat_id: int,
    message_id: int,
    raw_text: str,
    reply_to_msg: Optional[Dict[str, Any]] = None
) -> bool:
    """Dispatches `/setvoice`, `/voices`, `/say`, `/clone` commands cleanly."""
    lower_cmd = (raw_text or "").strip().split()[0].lower() if (raw_text or "").strip() else ""
    if lower_cmd.startswith("/setvoice"):
        bot._handle_setvoice_command(
            chat_id,
            message_id,
            raw_text=raw_text,
            reply_to_msg=reply_to_msg,
        )
        return True
    if lower_cmd.startswith("/voices"):
        bot._handle_voices_command(chat_id, message_id)
        return True
    if lower_cmd.startswith("/say") or lower_cmd.startswith("/clone"):
        bot._handle_say_command(
            chat_id,
            message_id,
            raw_text=raw_text,
            reply_to_msg=reply_to_msg,
        )
        return True
    return False


def try_handle_incoming_voice_sample(
    bot: Any,
    message: Dict[str, Any],
    chat_id: int,
    message_id: int,
    caption: str = ""
) -> bool:
    """
    Checks whether an incoming voice/audio/audio-doc message belongs to `/setvoice`
    (either via `/setvoice` caption or persistent `pending_setvoice:{chat_id}`).
    Returns `True` if handled by Voice Cloning, or `False` so normal voice chat runs untouched.
    """
    attached_audio = extract_audio_media(message)
    if not attached_audio:
        return False

    if caption and caption.split()[0].lower().startswith("/setvoice"):
        bot._handle_setvoice_command(
            chat_id,
            message_id,
            raw_text=caption,
            attached_media=attached_audio,
        )
        return True

    vc_file = (
        "/tmp/voice_clones.json"
        if os.environ.get("VERCEL")
        else os.path.join(os.path.dirname(os.path.abspath(__file__)), "voice_clones.json")
    )
    has_fast_pending = (
        "voice_clone_service" in sys.modules
        and _svc_fn("has_pending_voice_fast")(chat_id)
    )
    should_check_pending = (
        getattr(bot, "_voice_clone_store", None) is not None
        or has_fast_pending
        or os.path.exists(vc_file)
        or bool(
            (
                (os.environ.get("KV_REST_API_URL") or os.environ.get("UPSTASH_REDIS_REST_URL"))
                and (os.environ.get("KV_REST_API_TOKEN") or os.environ.get("UPSTASH_REDIS_REST_TOKEN"))
            )
            or os.environ.get("FIREBASE_PROJECT_ID")
            or os.environ.get("FIRESTORE_PROJECT_ID")
            or os.environ.get("NEXT_PUBLIC_FIREBASE_PROJECT_ID")
            or os.environ.get("FIREBASE_DATABASE_URL")
            or os.environ.get("FIREBASE_RTDB_URL")
        )
    )
    if not should_check_pending:
        return False

    store = get_voice_clone_store(bot)
    pending_name = store.pop_pending_voice(chat_id)
    if pending_name:
        complete_voice_registration(bot, chat_id, message_id, pending_name, attached_audio)
        return True

    return False
