"""
image_to_code_service.py - Vision Image-to-Code & Error Debugging Plugin (/code)
================================================================================
Extracts programming exercises, IDE/terminal errors, flowcharts, pseudocode, and UI
screenshots sent as Telegram `photo` or `image/* document`, generates runnable,
Khmer-commented code using Gemini Vision (`gemini_key_manager` + `model_config`,
supporting `AQ.` Vertex Express & `AIza` keys), and delivers clean syntax-highlighted
Telegram HTML blocks + portable code files + `/code-sandbox` Mini App button.

Zero-Regression Guarantees:
- Pure stdlib + lazy `requests` / existing repo helpers (`< 5ms` cold import).
- Never prints API keys, Bot Tokens, or raw base64 payloads in logs.
- Never executes generated code on the Vercel server.
- Uncaptioned photos fail closed to `"MATH"` on uncertainty so KaTeX Math Solver
  keeps 100% priority for homework equations.
"""

from __future__ import annotations

import base64
import html as _html
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple


MAX_IMAGE_BYTES = 8 * 1024 * 1024  # 8 MB hard limit
CODE_COMMANDS = frozenset({"/code", "/solve_code", "/fix_code"})
CODE_FORCE_REPLY_MARKER = "💻 <b>Image-to-Code (បម្លែងរូបភាពជាកូដ)</b>"

BOT_CAPABILITIES = [
    {
        "category": "ai",
        "command": "/code",
        "aliases": ["/solve_code", "/fix_code"],
        "short_desc": "បម្លែងរូបភាពលំហាត់ កូដ Error ឬ Flowchart ទៅជាកូដពេញលេញ",
        "usage": "/code [python|html|cpp|java|js] (ភ្ជាប់រូបភាព ឬ Reply លើរូប)",
        "example": "/code python",
        "menu_visible": True,
        "priority": 26,
    }
]

_NATURAL_CODE_CAPTION_RE = re.compile(
    r"(?:សរសេរកូដ|ផ្ដល់កូដ|ផ្តល់កូដ|កែកូដ|ជួសជុលកូដ|កែ\s*error|ជួសជុល\s*error|"
    r"បកជាកូដ|សរសេរកម្មវិធី|ដោះស្រាយកូដ|"
    r"\b(?:code|debug|fix\s*error|write\s*code|convert\s*to\s*code|"
    r"python|html|css|javascript|typescript|c\+\+|cpp|java|csharp|c#|php|sql|golang|rust|flowchart|pseudocode)\b)",
    re.IGNORECASE,
)

_LANG_TOKEN_MAP: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r"(?:\bc\+\+\b|\bcpp\b)", re.IGNORECASE), "cpp"),
    (re.compile(r"(?:\bc#\b|\bcsharp\b)", re.IGNORECASE), "csharp"),
    (re.compile(r"\b(?:python|py|python3)\b", re.IGNORECASE), "python"),
    (re.compile(r"\b(?:javascript|nodejs|node\.js|js)\b", re.IGNORECASE), "javascript"),
    (re.compile(r"\b(?:typescript|ts)\b", re.IGNORECASE), "typescript"),
    (re.compile(r"\b(?:html5?|html\s*/?\s*css)\b", re.IGNORECASE), "html"),
    (re.compile(r"\bcss3?\b", re.IGNORECASE), "css"),
    (re.compile(r"\bjava\b", re.IGNORECASE), "java"),
    (re.compile(r"\bsql|mysql|postgres(?:ql)?|sqlite\b", re.IGNORECASE), "sql"),
    (re.compile(r"\bphp\b", re.IGNORECASE), "php"),
    (re.compile(r"\bgo(?:lang)?\b", re.IGNORECASE), "go"),
    (re.compile(r"\brust\b", re.IGNORECASE), "rust"),
    (re.compile(r"\bkotlin\b", re.IGNORECASE), "kotlin"),
    (re.compile(r"\bswift\b", re.IGNORECASE), "swift"),
    (re.compile(r"\bbash|shell\b", re.IGNORECASE), "bash"),
    (re.compile(r"(?:^|\s)c(?:\s|$)", re.IGNORECASE), "c"),
)

_ALLOWED_IMAGE_MIMES = frozenset({"image/jpeg", "image/jpg", "image/png", "image/webp", "image/gif"})


def extract_requested_language(text: str) -> str:
    """Extracts an explicitly requested programming language from caption or command args."""
    s = (text or "").strip()
    if not s:
        return ""
    for pat, norm_lang in _LANG_TOKEN_MAP:
        if pat.search(s):
            return norm_lang
    return ""


def is_explicit_code_caption(caption: str) -> bool:
    """True when caption starts with `/code` (`/solve_code`, `/fix_code`) or asks naturally for code/debugging."""
    clean = (caption or "").strip()
    if not clean:
        return False
    first_tok = clean.split()[0].lower().split("@", 1)[0]
    if first_tok in CODE_COMMANDS:
        return True
    # Avoid hijacking other slash commands (`/ppt`, `/khmer`, `/math`, `/pc`, etc.)
    if first_tok.startswith("/"):
        return False
    return bool(_NATURAL_CODE_CAPTION_RE.search(clean))


def is_code_force_reply(reply_to_msg: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(reply_to_msg, dict):
        return False
    txt = str(reply_to_msg.get("text") or reply_to_msg.get("caption") or "")
    return "Image-to-Code (បម្លែងរូបភាពជាកូដ)" in txt


def is_code_session_active(_chat_id: int) -> bool:
    """Stateless command/caption router; ForceReply handles follow-up replies cleanly without sticky session theft."""
    return False


def _pick_image_from_message(
    photo: Any = None,
    document: Any = None,
) -> Optional[Tuple[str, str, int]]:
    """Extracts `(file_id, mime_type, file_size)` from Telegram `photo` list or `image/* document`."""
    if isinstance(photo, list) and photo:
        best = photo[-1] if isinstance(photo[-1], dict) else {}
        fid = str(best.get("file_id") or "").strip()
        if fid:
            return fid, "image/jpeg", int(best.get("file_size") or 0)
    if isinstance(document, dict):
        mime = str(document.get("mime_type") or "").strip().lower()
        fid = str(document.get("file_id") or "").strip()
        if fid and mime.startswith("image/"):
            safe_mime = mime if mime in _ALLOWED_IMAGE_MIMES else "image/jpeg"
            if safe_mime == "image/jpg":
                safe_mime = "image/jpeg"
            return fid, safe_mime, int(document.get("file_size") or 0)
    return None


def extract_code_media_target(
    photo: Any = None,
    document: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
) -> Optional[Tuple[str, str, int]]:
    """Checks current message first, then `reply_to_msg`, for a Telegram photo or `image/*` document."""
    direct = _pick_image_from_message(photo=photo, document=document)
    if direct:
        return direct
    if isinstance(reply_to_msg, dict):
        return _pick_image_from_message(
            photo=reply_to_msg.get("photo"),
            document=reply_to_msg.get("document"),
        )
    return None


def _normalize_mime_from_bytes(image_bytes: bytes, fallback_mime: str = "image/jpeg") -> str:
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if image_bytes.startswith(b"RIFF") and b"WEBP" in image_bytes[:16]:
        return "image/webp"
    if image_bytes.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if image_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    fb = (fallback_mime or "image/jpeg").lower().strip()
    return "image/jpeg" if fb == "image/jpg" else (fb if fb in _ALLOWED_IMAGE_MIMES else "image/jpeg")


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


def _call_gemini_vision(
    image_bytes: bytes,
    mime_type: str,
    prompt_text: str,
    max_output_tokens: int = 3500,
    temperature: float = 0.2,
    timeout_sec: Tuple[float, float] = (4.0, 20.0),
    fast_only: bool = False,
) -> Tuple[bool, str, str]:
    """Calls Gemini Vision REST API with multi-key rotation, cooldown failover & lite safety."""
    import requests
    import gemini_key_manager as _gkm
    import model_config as _mc

    keys = _gkm.get_all_gemini_keys()
    if not keys:
        return False, "", "មិនទាន់បានកំណត់ GEMINI_API_KEY នៅលើ Server ទេ។"
    healthy_keys = _gkm.filter_healthy_keys(keys, advance_rotation=True)

    candidates = _mc.get_fast_models() if fast_only else _mc.get_smart_models()
    b64_img = base64.b64encode(image_bytes).decode("ascii")
    norm_mime = _normalize_mime_from_bytes(image_bytes, fallback_mime=mime_type)

    parts = [
        {"inlineData": {"mimeType": norm_mime, "data": b64_img}},
        {"text": prompt_text},
    ]

    last_err = ""
    model_limit = 3 if fast_only else 5
    for model_name in candidates[:model_limit]:
        gen_cfg: Dict[str, Any] = {
            "temperature": float(temperature),
            "maxOutputTokens": int(max_output_tokens),
        }
        if _mc.supports_thinking_config(model_name):
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}

        model_404 = False
        for api_key in healthy_keys[:3]:
            if model_404:
                break
            for url in _gemini_generate_urls(model_name, api_key):
                try:
                    cur_payload: Dict[str, Any] = {
                        "contents": [{"role": "user", "parts": parts}],
                        "generationConfig": dict(gen_cfg),
                    }
                    resp = requests.post(
                        url,
                        headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": api_key},
                        json=cur_payload,
                        timeout=timeout_sec,
                    )
                    if resp.status_code == 400 and "thinkingConfig" in cur_payload.get("generationConfig", {}):
                        cur_payload["generationConfig"].pop("thinkingConfig", None)
                        resp = requests.post(
                            url,
                            headers={"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": api_key},
                            json=cur_payload,
                            timeout=timeout_sec,
                        )
                    if resp.status_code == 404:
                        last_err = f"{model_name}:HTTP404"
                        model_404 = True
                        continue
                    if resp.status_code != 200:
                        last_err = f"{model_name}:HTTP{resp.status_code}"
                        _gkm.report_key_error(api_key, status_code=resp.status_code, error_text=(resp.text or "")[:120])
                        if resp.status_code in (400, 401, 403, 429, 503):
                            continue
                        break

                    data = resp.json() or {}
                    txt_parts: List[str] = []
                    for cand in data.get("candidates") or []:
                        for p in ((cand.get("content") or {}).get("parts") or []):
                            if isinstance(p, dict) and p.get("text") and not p.get("thought"):
                                txt_parts.append(str(p["text"]))
                    joined = "\n".join(txt_parts).strip()
                    if joined:
                        return True, joined, ""
                    last_err = f"{model_name}:EmptyResponse"
                except Exception as exc:
                    last_err = f"{model_name}:{type(exc).__name__}"

    return False, "", last_err or "ប្រព័ន្ធ Gemini Vision កំពុងរវល់បណ្ដោះអាសន្ន"


def classify_uncaptioned_image(image_bytes: bytes, mime_type: str = "image/jpeg") -> str:
    """
    Lightweight Smart Auto-Detect classifier returning `'CODE'` or `'MATH'`.
    Always fails closed to `'MATH'` for tiny mock images (< 128 bytes) or API errors
    so KaTeX Math Solver keeps top priority for math homework.
    """
    if not image_bytes or len(image_bytes) < 128 or len(image_bytes) > MAX_IMAGE_BYTES:
        return "MATH"

    prompt = (
        "Classify this image into strictly one category: CODE or MATH.\n"
        "- Reply CODE ONLY if the image clearly shows source code, a coding exercise/pseudocode, "
        "an algorithm flowchart, an IDE/terminal/compiler error traceback, SQL schema, or a software/web UI mockup.\n"
        "- Reply MATH if it is mathematics, algebra, geometry, calculus, physics, chemistry, text reading, "
        "a document scan, or anything uncertain.\n"
        "Output ONLY one uppercase word: CODE or MATH."
    )
    ok, raw, _err = _call_gemini_vision(
        image_bytes=image_bytes,
        mime_type=mime_type,
        prompt_text=prompt,
        max_output_tokens=12,
        temperature=0.0,
        timeout_sec=(3.0, 5.5),
        fast_only=True,
    )
    if not ok:
        return "MATH"
    first_word = (raw or "").strip().upper().split()[0].strip(".,:;!?*") if (raw or "").strip() else ""
    return "CODE" if first_word == "CODE" else "MATH"


def build_image_to_code_prompt(instruction: str = "", target_lang: str = "") -> str:
    lang_rule = (
        f"អ្នកប្រើបានស្នើភាសាកូដគោលដៅ៖ `{target_lang}` — ត្រូវសរសេរកូដពេញលេញជា `{target_lang}` ជានិច្ច!"
        if target_lang
        else "ជ្រើសរើសភាសាកូដដែលត្រូវនឹងរូបភាព (ឬ Python ប្រសិនបើជារូប Flowchart / Pseudocode / លំហាត់ទូទៅ)។"
    )
    extra = f'\nសេចក្ដីបញ្ជាក់បន្ថែមពីអ្នកប្រើ៖ "{instruction.strip()}"' if (instruction or "").strip() else ""

    return (
        "អ្នកគឺជាវិស្វករសូហ្វវែរ និងគ្រូបង្រៀនសរសេរកូដជំនាញ (Khmer + English)។\n"
        "សូមពិនិត្យរូបភាពនេះដោយប្រុងប្រយ័ត្ន៖\n"
        "ប្រសិនបើរូបភាពព្រិលខ្លាំង ងងឹត ឬកាត់ដាច់អក្សរ/កូដរហូតមើលមិនច្បាស់ និងមិនអាចដោះស្រាយបានត្រឹមត្រូវ "
        "សូមចាប់ផ្ដើមចម្លើយដោយពាក្យ `[UNREADABLE_IMAGE]` ហើយពន្យល់យ៉ាងគួរសមជាភាសាខ្មែរថាផ្នែកណាមើលមិនច្បាស់។\n\n"
        "ប្រសិនបើមើលឃើញច្បាស់ សូមឆ្លើយជាភាសាខ្មែរតាមទម្រង់ខាងក្រោម៖\n"
        "📌 **សង្ខេបបញ្ហា / Error ដែលអានបានពីរូបភាព**\n"
        "- បញ្ជាក់ភាសាកម្មវិធី ឬប្រភេទលំហាត់/Error/UI ដែលឃើញក្នុងរូបភាពឱ្យច្បាស់។\n\n"
        "💻 **កូដពេញលេញអាចរត់បាន**\n"
        f"- {lang_rule}\n"
        "- ដាក់កូដក្នុង Markdown fenced code block (ឧ. ```python ... ``` ឬ ```html ... ``` ឬ ```cpp ... ```) "
        "ដោយមាន Comment ជាភាសាខ្មែរខ្លីៗងាយយល់ និងអាច Copy យកទៅរត់បានភ្លាម។\n\n"
        "🔍 **ការពន្យល់ជំហានៗ / មូលហេតុដែលកែ**\n"
        "- សង្ខេបជំហានដំណើរការ ឬមូលហេតុបង្ក Error និងវិធីកែឱ្យចំចំណុច។\n\n"
        "▶️ **លទ្ធផលរំពឹងទុក (Sample Output)**\n"
        "- បង្ហាញឧទាហរណ៍ Input/Output និង Time/Space Complexity (ប្រសិនបើជាលំហាត់ Algorithm)។"
        f"{extra}"
    )


def generate_code_from_image(
    image_bytes: bytes,
    mime_type: str = "image/jpeg",
    instruction: str = "",
    target_lang: str = "",
) -> Tuple[bool, str, str]:
    """Runs Gemini Vision Image-to-Code pipeline and returns `(ok, markdown_answer, error_text)`."""
    if not image_bytes:
        return False, "", "មិនអាចទាញយករូបភាពបានទេ។"
    if len(image_bytes) > MAX_IMAGE_BYTES:
        return False, "", "រូបភាពមានទំហំធំជាង 8MB — សូមផ្ញើរូបភាពដែលមានទំហំតូចជាង 8MB។"

    eff_lang = target_lang or extract_requested_language(instruction)
    prompt = build_image_to_code_prompt(instruction=instruction, target_lang=eff_lang)
    return _call_gemini_vision(
        image_bytes=image_bytes,
        mime_type=mime_type,
        prompt_text=prompt,
        max_output_tokens=3600,
        temperature=0.2,
        timeout_sec=(5.0, 22.0),
        fast_only=False,
    )


def _deliver_code_answer(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    answer: str,
    user_prompt: str = "",
) -> None:
    """
    Delivers the formatted code solution reusing existing `_handle_code_response` (portable file +
    `<pre><code>` HTML chunks + Sandbox Mini App button), with safe standalone fallback for minimal mocks.
    """
    if "[UNREADABLE_IMAGE]" in (answer or ""):
        cleaned = (answer or "").replace("[UNREADABLE_IMAGE]", "").strip()
        msg = (
            "📷 <b>រូបភាពរាងព្រិល ឬមើលអក្សរ/កូដមិនសូវច្បាស់!</b>\n\n"
            f"{_html.escape(cleaned[:1200])}\n\n"
            "💡 <i>សូមជួយថតឬ Screenshot រូបភាពឱ្យច្បាស់ និងភ្លឺជាងមុន រួចផ្ញើមកវិញជាមួយ <code>/code</code> ។</i>"
        )
        bot.send_message(chat_id, msg, reply_to_message_id=message_id, parse_mode="HTML")
        return

    import code_formatter as _cf

    formatted_answer = answer or ""
    if not _cf.has_fenced_code_block(formatted_answer):
        # Safety wrap if Gemini returned plain text without markdown code fence
        lang_hint = extract_requested_language(user_prompt) or "text"
        formatted_answer = f"💻 **លទ្ធផលកូដ៖**\n\n```{lang_hint}\n{formatted_answer.strip()}\n```"

    if hasattr(bot, "_handle_code_response"):
        bot._handle_code_response(chat_id, message_id or 0, formatted_answer, user_prompt=user_prompt)
        return

    # Minimal mock-bot fallback (HTML-escaped & cleanly split across chunks without breaking <pre><code>)
    chunks = _cf.format_code_message_chunks(formatted_answer, max_chars=3750)
    total = len(chunks)
    for idx, ch in enumerate(chunks):
        prefix = f"<i>(ភាគ {idx + 1}/{total})</i>\n\n" if total > 1 else ""
        bot.send_message(
            chat_id,
            prefix + ch,
            reply_to_message_id=message_id if idx == 0 else None,
            parse_mode="HTML",
        )


def dispatch_code_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    photo: Any = None,
    document: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    from_force_reply: bool = False,
    update_id: Optional[int] = None,
    extra_args: Optional[str] = None,
) -> bool:
    """
    Main Image-to-Code command/caption/reply entry point.
    Supports Telegram `photo`, `image/* document`, `/code [lang]`, natural-language captions,
    and ForceReply / replying `/code` onto a previously sent screenshot.
    """
    media = extract_code_media_target(photo=photo, document=document, reply_to_msg=reply_to_msg)
    clean_instr = (raw_text or "").strip()
    target_lang = extract_requested_language(clean_instr)

    if not media:
        # Prompt user cleanly with ForceReply to attach a screenshot or photo of code/error/flowchart
        bot.send_message(
            chat_id,
            f"{CODE_FORCE_REPLY_MARKER}\n\n"
            "សូមផ្ញើ <b>រូបភាព / Screenshot</b> (លំហាត់សរសេរកូដ, Error Terminal, Flowchart ឬ UI) ភ្ជាប់ជាមួយ Caption៖\n"
            "• <code>/code</code> ឬ <code>/code python</code> / <code>/code html</code> / <code>/code cpp</code>\n"
            "• ឬសរសេរសាមញ្ញដូច៖ <code>កែ error នេះ</code> ឬ <code>បកជាកូដ JavaScript</code>\n"
            "• ឬ Reply ពាក្យ <code>/code</code> លើរូបភាពដែលអ្នកបានផ្ញើរួច!",
            reply_to_message_id=message_id,
            reply_markup={"force_reply": True, "selective": True},
            parse_mode="HTML",
        )
        return True

    file_id, mime_type, meta_size = media
    if meta_size > MAX_IMAGE_BYTES:
        bot.send_message(
            chat_id,
            "⚠️ រូបភាពមានទំហំធំជាង 8MB (កម្រិតអនុញ្ញាតអតិបរមា 8MB)។ សូមបង្រួម ឬថតសាជាថ្មី។",
            reply_to_message_id=message_id,
        )
        return True

    if hasattr(bot, "send_chat_action"):
        bot.send_chat_action(chat_id, "typing")

    image_bytes = bot.get_file_bytes(file_id)
    if not image_bytes:
        bot.send_message(
            chat_id,
            "❌ មិនអាចទាញយករូបភាពពី Telegram បានទេ។ សូមព្យាយាមផ្ញើម្ដងទៀត។",
            reply_to_message_id=message_id,
        )
        return True

    if len(image_bytes) > MAX_IMAGE_BYTES:
        bot.send_message(
            chat_id,
            "⚠️ រូបភាពមានទំហំធំជាង 8MB (កម្រិតអនុញ្ញាតអតិបរមា 8MB)។ សូមផ្ញើរូបភាពតូចជាង 8MB។",
            reply_to_message_id=message_id,
        )
        return True

    ok, answer, err = generate_code_from_image(
        image_bytes=image_bytes,
        mime_type=mime_type,
        instruction=clean_instr,
        target_lang=target_lang,
    )
    if not ok:
        print(f"[ImageToCode Gemini Error] bytes={len(image_bytes)} err={err[:120]}")
        bot.send_message(
            chat_id,
            f"⚠️ មិនអាចវិភាគរូបភាពកូដបានទេនៅពេលនេះ ({_html.escape(err[:120])}) — សូមព្យាយាមម្ដងទៀត។",
            reply_to_message_id=message_id,
            parse_mode="HTML",
        )
        return True

    _deliver_code_answer(
        bot=bot,
        chat_id=chat_id,
        message_id=message_id,
        answer=answer,
        user_prompt=clean_instr or f"code {target_lang}".strip(),
    )
    return True


def try_handle_smart_uncaptioned_code_image(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    image_bytes: bytes,
    mime_type: str = "image/jpeg",
) -> bool:
    """
    Runs lightweight CODE vs MATH classification on uncaptioned screenshots/photos.
    Returns True ONLY when the image is clearly code/error/flowchart/UI;
    returns False for math homework or unclear images so KaTeX Math Solver runs untouched.
    """
    if not image_bytes or len(image_bytes) < 128 or len(image_bytes) > MAX_IMAGE_BYTES:
        return False

    kind = classify_uncaptioned_image(image_bytes, mime_type=mime_type)
    if kind != "CODE":
        return False

    if hasattr(bot, "send_chat_action"):
        bot.send_chat_action(chat_id, "typing")

    ok, answer, err = generate_code_from_image(
        image_bytes=image_bytes,
        mime_type=mime_type,
        instruction="",
        target_lang="",
    )
    if not ok:
        print(f"[ImageToCode AutoDetect Error] bytes={len(image_bytes)} err={err[:120]}")
        return False

    _deliver_code_answer(
        bot=bot,
        chat_id=chat_id,
        message_id=message_id,
        answer=answer,
        user_prompt="image to code",
    )
    return True
