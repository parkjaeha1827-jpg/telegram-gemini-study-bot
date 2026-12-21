"""
code_sandbox_plugin.py - Stateless Snippet Store & Sandboxed Interactive Code Mini App
-------------------------------------------------------------------------------------
Provides:
1. Auto-bundling for separated HTML + CSS + JS fenced code blocks from AI replies.
2. Zero-DB & optional KV/Firestore stateless snippet persistence (never relies on `/tmp`):
   - Short snippets (compressed zlib + base64url <= 1400 bytes) live directly in `#z=...`
   - Longer snippets use HMAC-signed Telegram `sendDocument` file_id (`?fid=...&lang=...&sig=...`)
     served cleanly via `GET /api/code-sandbox/raw` (max 256 KB, zero Bot Token leak).
3. Sandboxed Interactive Mini App UI (`GET /code-sandbox`, `Cache-Control: no-store`):
   - Crisp Khmer typography (`Noto Sans Khmer` / `Khmer OS Battambang` / `Khmer OS Siemreap`)
   - Tab 1 `📝 កូដ`: Editor/Viewer, Language selector, Copy, Download, Insert HTML Demo
   - Tab 2 `▶️ លទ្ធផល`: `<iframe sandbox="allow-scripts" referrerpolicy="no-referrer">`
     HTML/CSS/JS live preview + Mobile/PC viewport toggle + isolated Console panel
   - Tab 3 `🐍 Python`: Strictly lazy-loaded Pyodide WASM runner (only on Run click),
     Stdin input lines, colored Output/Error, and desktop-library notice (`tkinter`, etc.)
4. Isolated `/sandbox` command & `cs_act:` callback handlers + `BOT_CAPABILITIES` for `/help`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html as _html
import json
import os
import re
import time
import urllib.parse
import uuid
import zlib
from typing import Any, Dict, List, Optional, Tuple

import code_formatter as _cf


BOT_CAPABILITIES = [
    {
        "category": "ai",
        "command": "/sandbox",
        "aliases": ["/code_sandbox"],
        "short_desc": "បើក Code Sandbox Mini App (HTML/CSS/JS Preview & Python Pyodide)",
        "usage": "/sandbox",
        "example": "/sandbox",
        "menu_visible": True,
        "priority": 28,
    }
]

DEFAULT_VERCEL_HOST = "https://telegram-gemini-study-bot-w6jg.vercel.app"
SANDBOX_CACHE_BUST = "cs1"
MAX_ZLIB_URL_LEN = 1400
MAX_RAW_CODE_BYTES = 262144  # 256 KB strict cap
KV_TTL_SECONDS = 86400       # 24 hours
_RATE_WINDOW_SEC = 60.0
_RATE_MAX_CALLS = 30
_RATE_BUCKETS: Dict[str, List[float]] = {}

_ALLOWED_LANG_SET = {
    "html", "css", "javascript", "typescript", "jsx", "tsx", "python",
    "java", "c", "cpp", "csharp", "go", "rust", "ruby", "php", "sql",
    "json", "yaml", "xml", "bash", "powershell", "batch", "markdown",
    "dart", "kotlin", "swift", "r", "lua", "text",
}

LANG_EXTENSIONS: Dict[str, str] = {
    "html": ".html",
    "css": ".css",
    "javascript": ".js",
    "typescript": ".ts",
    "jsx": ".jsx",
    "tsx": ".tsx",
    "python": ".py",
    "java": ".java",
    "c": ".c",
    "cpp": ".cpp",
    "csharp": ".cs",
    "go": ".go",
    "rust": ".rs",
    "ruby": ".rb",
    "php": ".php",
    "sql": ".sql",
    "json": ".json",
    "yaml": ".yaml",
    "xml": ".xml",
    "bash": ".sh",
    "powershell": ".ps1",
    "batch": ".bat",
    "markdown": ".md",
    "dart": ".dart",
    "kotlin": ".kt",
    "swift": ".swift",
    "text": ".txt",
}


def get_public_base_url() -> str:
    """Resolves the HTTPS base URL of the deployment without importing heavy modules."""
    for env_key in ("VERCEL_HOST", "PUBLIC_BASE_URL", "VERCEL_PROJECT_PRODUCTION_URL", "VERCEL_URL"):
        raw = (os.environ.get(env_key) or "").strip().rstrip("/")
        if raw:
            return raw if raw.startswith("http") else f"https://{raw}"
    return DEFAULT_VERCEL_HOST


def _get_sandbox_secret() -> bytes:
    """Returns server HMAC signing secret (prefers `SANDBOX_SECRET`, else derived from `TELEGRAM_BOT_TOKEN`)."""
    explicit = (os.environ.get("SANDBOX_SECRET") or "").strip()
    if explicit:
        return explicit.encode("utf-8")
    tok = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if tok:
        return hmac.new(b"code_sandbox_secret_v1", tok.encode("utf-8"), hashlib.sha256).digest()
    return b"code_sandbox_offline_default_hmac_key"


def compute_sandbox_sig(file_id: str, lang: str = "text") -> str:
    """Computes a 24-hex HMAC-SHA256 signature binding `(file_id, normalized_lang)`."""
    clean_fid = str(file_id or "").strip()
    clean_lang = _cf.normalize_language(lang)
    msg = f"{clean_fid}:{clean_lang}".encode("utf-8")
    return hmac.new(_get_sandbox_secret(), msg, hashlib.sha256).hexdigest()[:24]


def verify_sandbox_sig(file_id: str, lang: str, sig: str) -> bool:
    """Constant-time verification of the sandbox raw-file HMAC signature."""
    clean_fid = str(file_id or "").strip()
    clean_sig = str(sig or "").strip()
    if not clean_fid or not clean_sig:
        return False
    expected = compute_sandbox_sig(clean_fid, lang)
    return hmac.compare_digest(expected, clean_sig)


def _bundle_web_blocks(
    html_code: str,
    css_parts: List[str],
    js_parts: List[str],
) -> str:
    """Merges separate HTML, CSS, and JS fenced blocks into one self-contained HTML preview bundle."""
    css_merged = "\n\n".join(p.strip() for p in css_parts if (p or "").strip())
    js_merged = "\n\n".join(p.strip() for p in js_parts if (p or "").strip())

    if html_code and html_code.strip():
        doc = html_code.strip()
        if css_merged and css_merged not in doc:
            style_block = f"<style>\n{css_merged}\n</style>"
            if re.search(r"</head>", doc, re.IGNORECASE):
                doc = re.sub(r"</head>", lambda _m: f"{style_block}\n</head>", doc, count=1, flags=re.IGNORECASE)
            elif re.search(r"<body[^>]*>", doc, re.IGNORECASE):
                doc = re.sub(r"(<body[^>]*>)", lambda m: f"{style_block}\n{m.group(1)}", doc, count=1, flags=re.IGNORECASE)
            else:
                doc = f"{style_block}\n{doc}"
        if js_merged and js_merged not in doc:
            script_block = f"<script>\n{js_merged}\n</script>"
            if re.search(r"</body>", doc, re.IGNORECASE):
                doc = re.sub(r"</body>", lambda _m: f"{script_block}\n</body>", doc, count=1, flags=re.IGNORECASE)
            else:
                doc = f"{doc}\n{script_block}"
        return doc

    # Standalone CSS and/or JS without explicit HTML wrapper
    style_tag = f"<style>\n{css_merged}\n</style>" if css_merged else ""
    script_tag = f"<script>\n{js_merged}\n</script>" if js_merged else ""
    return (
        "<!DOCTYPE html>\n"
        "<html lang=\"km\">\n"
        "<head>\n"
        "  <meta charset=\"UTF-8\">\n"
        "  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\">\n"
        "  <title>Code Sandbox Demo</title>\n"
        f"  {style_tag}\n"
        "</head>\n"
        "<body style=\"font-family:'Noto Sans Khmer','Khmer OS Battambang',sans-serif;padding:16px;\">\n"
        "  <div id=\"app\" class=\"container card\">\n"
        "    <h2>Code Sandbox Preview</h2>\n"
        "    <p>លទ្ធផល CSS / JavaScript នឹងបង្ហាញនៅទីនេះ ឬក្នុង Console ខាងក្រោម។</p>\n"
        "    <button id=\"demo-btn\">Click Demo Button</button>\n"
        "  </div>\n"
        f"  {script_tag}\n"
        "</body>\n"
        "</html>"
    )


def extract_and_bundle_code(raw_text: str, keep_tg_sdk: bool = False) -> Optional[Dict[str, Any]]:
    """
    Extracts code blocks from Markdown text and builds an execution/viewing bundle:
    - Web bundles combine HTML + CSS + JS from the same message automatically.
    - Returns None when no fenced code block exists.
    """
    segments = _cf.split_markdown_segments(raw_text or "", keep_tg_sdk=keep_tg_sdk)
    code_blocks = [
        {"lang": seg["lang"] or "text", "code": seg["text"]}
        for seg in segments
        if seg.get("type") == "code" and (seg.get("text") or "").strip()
    ]
    if not code_blocks:
        return None

    html_blocks = [b["code"] for b in code_blocks if b["lang"] == "html"]
    css_blocks = [b["code"] for b in code_blocks if b["lang"] == "css"]
    js_blocks = [b["code"] for b in code_blocks if b["lang"] == "javascript"]
    py_blocks = [b["code"] for b in code_blocks if b["lang"] == "python"]

    has_web = bool(html_blocks or css_blocks or js_blocks)
    bundled_html = ""
    if has_web:
        # Pick largest HTML block as main document if multiple HTML blocks exist
        main_html = max(html_blocks, key=len) if html_blocks else ""
        bundled_html = _bundle_web_blocks(main_html, css_blocks, js_blocks)

    if html_blocks:
        primary_lang = "html"
        primary_code = bundled_html if (css_blocks or js_blocks) else max(html_blocks, key=len)
        runner_kind = "web"
    elif css_blocks and js_blocks:
        primary_lang = "html"
        primary_code = bundled_html
        runner_kind = "web"
    elif js_blocks:
        primary_lang = "javascript"
        primary_code = "\n\n".join(js_blocks)
        runner_kind = "web"
    elif css_blocks:
        primary_lang = "css"
        primary_code = "\n\n".join(css_blocks)
        runner_kind = "web"
    elif py_blocks:
        primary_lang = "python"
        primary_code = "\n\n".join(py_blocks)
        runner_kind = "python"
    else:
        primary_lang = code_blocks[0]["lang"] or "text"
        primary_code = code_blocks[0]["code"]
        runner_kind = "viewer"

    ext = LANG_EXTENSIONS.get(primary_lang, ".txt")
    filename = f"sandbox_{primary_lang}{ext}"
    if primary_lang == "html":
        filename = "index.html"
    elif primary_lang == "python":
        filename = "main.py"
    elif primary_lang == "javascript":
        filename = "script.js"
    elif primary_lang == "css":
        filename = "style.css"

    return {
        "ok": True,
        "primary_lang": primary_lang,
        "code": primary_code,
        "bundled_html": bundled_html,
        "filename": filename,
        "runner_kind": runner_kind,
        "blocks": code_blocks,
    }


def encode_zlib_fragment(payload: Dict[str, Any]) -> str:
    """Compresses compact JSON dict with zlib + URL-safe Base64 (for `#z=` URL fragments)."""
    raw_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    compressed = zlib.compress(raw_bytes, level=9)
    return base64.urlsafe_b64encode(compressed).decode("ascii").rstrip("=")


def decode_zlib_fragment(token: str) -> Optional[Dict[str, Any]]:
    """Decodes `#z=` URL fragment token back to dict (helper for offline verification/tests)."""
    clean = (token or "").strip()
    if not clean:
        return None
    pad = "=" * ((4 - (len(clean) % 4)) % 4)
    raw = zlib.decompress(base64.urlsafe_b64decode(clean + pad))
    parsed = json.loads(raw.decode("utf-8"))
    return parsed if isinstance(parsed, dict) else None


def _kv_config() -> Tuple[str, str]:
    url = (os.environ.get("KV_REST_API_URL") or os.environ.get("UPSTASH_REDIS_REST_URL") or "").strip().rstrip("/")
    tok = (os.environ.get("KV_REST_API_TOKEN") or os.environ.get("UPSTASH_REDIS_REST_TOKEN") or "").strip()
    return url, tok


def _firestore_config() -> Tuple[str, str]:
    proj = (os.environ.get("FIREBASE_PROJECT_ID") or os.environ.get("FIRESTORE_PROJECT_ID") or "").strip()
    key = (os.environ.get("FIREBASE_API_KEY") or "").strip()
    return proj, key


def save_snippet_remote(code: str, lang: str, filename: str, bundled_html: str = "") -> Optional[str]:
    """
    Tier 1 Persistent Store (Vercel KV / Upstash Redis with 24h TTL, or Firestore if configured).
    Returns `sid` on success, or None when no persistent KV/DB is configured.
    """
    kv_url, kv_tok = _kv_config()
    fb_proj, fb_key = _firestore_config()
    if not (kv_url and kv_tok) and not fb_proj:
        return None

    sid = f"cs_{uuid.uuid4().hex[:10]}"
    record = {
        "id": sid,
        "lang": _cf.normalize_language(lang),
        "code": str(code or "")[:MAX_RAW_CODE_BYTES],
        "filename": str(filename or "snippet.txt")[:80],
        "bundled_html": str(bundled_html or "")[:MAX_RAW_CODE_BYTES],
        "ts": int(time.time()),
    }
    raw_json = json.dumps(record, ensure_ascii=False)

    if kv_url and kv_tok:
        try:
            import requests
            resp = requests.post(
                f"{kv_url}/set/code_sandbox:{sid}",
                headers={"Authorization": f"Bearer {kv_tok}"},
                params={"EX": str(KV_TTL_SECONDS)},
                data=raw_json.encode("utf-8"),
                timeout=3.5,
            )
            if resp.status_code == 200:
                return sid
        except Exception as e:
            print(f"[CodeSandbox KV Save Warning] {e}")

    if fb_proj:
        try:
            import requests
            url = (
                f"https://firestore.googleapis.com/v1/projects/{fb_proj}"
                f"/databases/(default)/documents/code_sandbox/{sid}"
            )
            if fb_key:
                url += f"?key={urllib.parse.quote(fb_key)}"
            body = {
                "fields": {
                    "lang": {"stringValue": record["lang"]},
                    "code": {"stringValue": record["code"]},
                    "filename": {"stringValue": record["filename"]},
                    "bundled_html": {"stringValue": record["bundled_html"]},
                    "ts": {"integerValue": str(record["ts"])},
                }
            }
            resp = requests.patch(url, json=body, timeout=3.5)
            if resp.status_code in (200, 201):
                return sid
        except Exception as e:
            print(f"[CodeSandbox Firestore Save Warning] {e}")

    return None


def load_snippet_remote(sid: str) -> Optional[Dict[str, Any]]:
    """Loads snippet saved in Tier 1 (KV/Firestore) with 24h expiry guard."""
    clean_sid = re.sub(r"[^a-zA-Z0-9_\-]", "", sid or "")
    if not clean_sid or len(clean_sid) > 48:
        return None
    kv_url, kv_tok = _kv_config()
    if kv_url and kv_tok:
        try:
            import requests
            resp = requests.get(
                f"{kv_url}/get/code_sandbox:{clean_sid}",
                headers={"Authorization": f"Bearer {kv_tok}"},
                timeout=3.5,
            )
            if resp.status_code == 200:
                val = resp.json().get("result")
                if val:
                    parsed = json.loads(val) if isinstance(val, str) else val
                    if isinstance(parsed, dict) and parsed.get("code") is not None:
                        return parsed
        except Exception as e:
            print(f"[CodeSandbox KV Read Warning] {e}")

    fb_proj, fb_key = _firestore_config()
    if fb_proj:
        try:
            import requests
            url = (
                f"https://firestore.googleapis.com/v1/projects/{fb_proj}"
                f"/databases/(default)/documents/code_sandbox/{clean_sid}"
            )
            if fb_key:
                url += f"?key={urllib.parse.quote(fb_key)}"
            resp = requests.get(url, timeout=3.5)
            if resp.status_code == 200:
                fields = resp.json().get("fields") or {}
                ts_val = int(fields.get("ts", {}).get("integerValue", 0) or 0)
                if ts_val and (time.time() - ts_val) > KV_TTL_SECONDS:
                    return None
                code_val = fields.get("code", {}).get("stringValue")
                if code_val is not None:
                    return {
                        "id": clean_sid,
                        "lang": fields.get("lang", {}).get("stringValue") or "text",
                        "code": code_val,
                        "filename": fields.get("filename", {}).get("stringValue") or "snippet.txt",
                        "bundled_html": fields.get("bundled_html", {}).get("stringValue") or "",
                    }
        except Exception as e:
            print(f"[CodeSandbox Firestore Read Warning] {e}")

    return None


def _check_rate_limit(bucket_key: str) -> bool:
    """Bounded per-key in-memory rate check."""
    now = time.monotonic()
    hist = _RATE_BUCKETS.setdefault(bucket_key, [])
    hist[:] = [t for t in hist if (now - t) < _RATE_WINDOW_SEC]
    if len(hist) >= _RATE_MAX_CALLS:
        return False
    hist.append(now)
    if len(_RATE_BUCKETS) > 512:
        # Opportunistically trim stale buckets
        for k in list(_RATE_BUCKETS.keys())[:128]:
            if k != bucket_key:
                _RATE_BUCKETS.pop(k, None)
    return True


def serve_code_sandbox_raw(query_params: Dict[str, List[str]]) -> Tuple[int, Dict[str, Any]]:
    """
    Endpoint handler for `GET /api/code-sandbox/raw`:
    - Supports `?sid=<id>` (KV/Firestore) or `?fid=<file_id>&lang=<lang>&sig=<hmac>` (Telegram Cloud).
    - Rejects missing/invalid HMAC signatures with HTTP 403.
    - Enforces 256 KB max file size and never exposes `TELEGRAM_BOT_TOKEN`.
    """
    sid = str((query_params.get("sid") or [""])[0] or "").strip()
    if sid:
        if not _check_rate_limit(f"sid:{sid}"):
            return 429, {"ok": False, "error": "Too many requests"}
        doc = load_snippet_remote(sid)
        if not doc:
            return 404, {"ok": False, "error": "Snippet not found or expired"}
        return 200, {
            "ok": True,
            "code": str(doc.get("code") or "")[:MAX_RAW_CODE_BYTES],
            "lang": _cf.normalize_language(doc.get("lang") or "text"),
            "filename": str(doc.get("filename") or "snippet.txt"),
            "bundled_html": str(doc.get("bundled_html") or "")[:MAX_RAW_CODE_BYTES],
        }

    fid = str((query_params.get("fid") or [""])[0] or "").strip()
    raw_lang = str((query_params.get("lang") or ["text"])[0] or "text").strip().lower()
    sig = str((query_params.get("sig") or [""])[0] or "").strip()
    clean_lang = _cf.normalize_language(raw_lang)
    if clean_lang not in _ALLOWED_LANG_SET:
        clean_lang = "text"

    if not fid or not sig or not verify_sandbox_sig(fid, raw_lang, sig):
        # Allow signature bound to normalized language as well
        if not fid or not sig or not verify_sandbox_sig(fid, clean_lang, sig):
            return 403, {"ok": False, "error": "Invalid or missing HMAC signature"}

    if not _check_rate_limit(f"fid:{fid}"):
        return 429, {"ok": False, "error": "Rate limit exceeded"}

    bot_token = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not bot_token:
        return 503, {"ok": False, "error": "Bot token not configured"}

    try:
        import requests
        r_meta = requests.get(
            f"https://api.telegram.org/bot{bot_token}/getFile",
            params={"file_id": fid},
            timeout=10.0,
        )
        if r_meta.status_code != 200:
            return 404, {"ok": False, "error": "File lookup failed"}
        meta_json = r_meta.json()
        res_obj = meta_json.get("result") or {}
        file_size = int(res_obj.get("file_size") or 0)
        file_path = str(res_obj.get("file_path") or "").strip()
        if file_size > MAX_RAW_CODE_BYTES:
            return 413, {"ok": False, "error": "Code file exceeds 256 KB limit"}
        if not file_path:
            return 404, {"ok": False, "error": "File path unavailable"}

        r_file = requests.get(
            f"https://api.telegram.org/file/bot{bot_token}/{file_path}",
            timeout=12.0,
        )
        if r_file.status_code != 200:
            return 404, {"ok": False, "error": "File download failed"}
        raw_bytes = r_file.content or b""
        if len(raw_bytes) > MAX_RAW_CODE_BYTES:
            return 413, {"ok": False, "error": "Code file exceeds 256 KB limit"}

        code_txt = raw_bytes.decode("utf-8", errors="replace")
        ext = LANG_EXTENSIONS.get(clean_lang, ".txt")
        return 200, {
            "ok": True,
            "code": code_txt,
            "lang": clean_lang,
            "filename": f"sandbox_{clean_lang}{ext}",
        }
    except Exception as exc:
        print(f"[CodeSandbox Raw Fetch Warning] {type(exc).__name__}")
        return 502, {"ok": False, "error": "Upstream retrieval error"}


def build_sandbox_url(
    bundle: Optional[Dict[str, Any]],
    bot: Any = None,
    chat_id: Optional[int] = None,
    reply_to_message_id: Optional[int] = None,
    existing_file_id: Optional[str] = None,
) -> str:
    """
    Constructs a cold-start-proof Mini App `/code-sandbox` URL:
    1. If KV/Firestore exists -> `?v=cs1&sid=<id>`
    2. Else if compressed zlib `#z=...` <= 1400 bytes -> `<base>/code-sandbox?v=cs1#z=...`
    3. Else uses `existing_file_id` or uploads clean snippet via `bot.send_document`
       -> `<base>/code-sandbox?v=cs1&fid=<fid>&lang=<lang>&sig=<hmac>`
    """
    base = get_public_base_url()
    if not bundle:
        return f"{base}/code-sandbox?v={SANDBOX_CACHE_BUST}"

    lang = _cf.normalize_language(bundle.get("primary_lang") or "text")
    code = str(bundle.get("code") or "")
    filename = str(bundle.get("filename") or f"sandbox_{lang}{LANG_EXTENSIONS.get(lang, '.txt')}")
    bundled_html = str(bundle.get("bundled_html") or "")

    # Tier 1: Optional KV / Firestore (24h TTL)
    sid = save_snippet_remote(code=code, lang=lang, filename=filename, bundled_html=bundled_html)
    if sid:
        return f"{base}/code-sandbox?v={SANDBOX_CACHE_BUST}&sid={urllib.parse.quote(sid)}"

    # Tier 2A: Compact URL fragment `#z=...` (Stateless Zero-DB, <= 1400 bytes)
    compact_payload: Dict[str, Any] = {"l": lang, "c": code, "f": filename}
    if bundled_html and bundled_html != code:
        compact_payload["w"] = bundled_html
    try:
        z_token = encode_zlib_fragment(compact_payload)
        if len(z_token) <= MAX_ZLIB_URL_LEN:
            return f"{base}/code-sandbox?v={SANDBOX_CACHE_BUST}#z={z_token}"
    except Exception:
        pass

    # Tier 2B: Long code -> HMAC-signed Telegram Cloud Document `fid`
    fid = existing_file_id if (existing_file_id and existing_file_id != "ok") else None
    if not fid and bot is not None and chat_id is not None and hasattr(bot, "send_document"):
        doc_bytes = code.encode("utf-8")[:MAX_RAW_CODE_BYTES]
        cap = f"📄 <b>{_html.escape(filename)}</b> — ចុចប៊ូតុង Mini App ខាងក្រោមដើម្បីតេស្ដ ឬមើលកូដ"
        try:
            sent_fid = bot.send_document(
                chat_id=chat_id,
                file_bytes=doc_bytes,
                filename=filename,
                mime_type="text/html" if lang == "html" else "text/plain",
                caption=cap,
                reply_to_message_id=reply_to_message_id,
                parse_mode="HTML",
            )
            if sent_fid and sent_fid != "ok":
                fid = sent_fid
        except Exception as e:
            print(f"[CodeSandbox Doc Upload Warning] {e}")

    if fid:
        sig = compute_sandbox_sig(fid, lang)
        qs = urllib.parse.urlencode({"v": SANDBOX_CACHE_BUST, "fid": fid, "lang": lang, "sig": sig})
        return f"{base}/code-sandbox?{qs}"

    # Fallback: truncate cleanly into #z= if bot.send_document wasn't available (e.g. offline)
    trunc_payload = {"l": lang, "c": code[:900], "f": filename}
    try:
        return f"{base}/code-sandbox?v={SANDBOX_CACHE_BUST}#z={encode_zlib_fragment(trunc_payload)}"
    except Exception:
        return f"{base}/code-sandbox?v={SANDBOX_CACHE_BUST}"


def build_sandbox_button(bundle: Optional[Dict[str, Any]], sandbox_url: str) -> Dict[str, Any]:
    """Builds the Telegram Inline Keyboard WebApp button matching the code language."""
    kind = (bundle or {}).get("runner_kind", "viewer")
    label = (
        "▶️ តេស្ដកូដក្នុង Mini App"
        if kind in ("web", "python")
        else "👁️ មើលកូដច្បាស់ (Khmer Font)"
    )
    return {"text": label, "web_app": {"url": sandbox_url}}


def dispatch_sandbox_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
) -> bool:
    """Handles `/sandbox` & `/code_sandbox` to open an interactive Code Sandbox Mini App anytime."""
    url = f"{get_public_base_url()}/code-sandbox?v={SANDBOX_CACHE_BUST}"
    msg = (
        "💻 <b>Code Sandbox — កែកូដ &amp; តេស្ដផ្ទាល់ក្នុង Telegram Mini App</b>\n\n"
        "• <b>HTML / CSS / JS Live Preview:</b> មើលលទ្ធផល + Console (<code>console.log</code>/<code>error</code>)\n"
        "• <b>Python (Pyodide WASM):</b> រត់កូដ Python លើ Browser + Stdin ដោយគ្មានប៉ះពាល់ Server\n"
        "• <b>Khmer Font Crisp View:</b> មើល និង Copy កូដគ្រប់ភាសាបានច្បាស់ស្អាត\n\n"
        "👇 ចុចប៊ូតុងខាងក្រោមដើម្បីបើក Code Sandbox ឬសាកឧទាហរណ៍៖"
    )
    markup = {
        "inline_keyboard": [
            [{"text": "▶️ បើក Code Sandbox ផ្ទាល់", "web_app": {"url": url}}],
            [
                {"text": "🌐 ឧទាហរណ៍ HTML/JS", "callback_data": "cs_act:demo_web"},
                {"text": "🐍 ឧទាហរណ៍ Python", "callback_data": "cs_act:demo_py"},
            ],
        ]
    }
    bot.send_message(
        chat_id,
        msg,
        reply_to_message_id=message_id,
        reply_markup=markup,
        parse_mode="HTML",
    )
    return True


def handle_sandbox_callback(
    bot: Any,
    cq_id: str,
    data: str,
    chat_id: int,
    message_id: Optional[int],
) -> bool:
    """Handles `cs_act:` inline callbacks cleanly inside isolated error boundary."""
    if not (data or "").startswith("cs_act:"):
        return False
    if hasattr(bot, "answer_callback_query"):
        try:
            bot.answer_callback_query(cq_id)
        except Exception:
            pass

    action = data.split(":", 1)[1].strip().lower()
    if action == "demo_web":
        sample_md = (
            "🌐 **ឧទាហរណ៍គេហទំព័រសួស្ដីជាភាសាខ្មែរ (HTML + CSS + JS)**\n\n"
            "```html\n"
            "<!DOCTYPE html>\n"
            "<html lang=\"km\">\n"
            "<head><meta charset=\"UTF-8\"><title>Demo</title></head>\n"
            "<body style=\"font-family:'Noto Sans Khmer',sans-serif;text-align:center;padding:24px;\">\n"
            "  <h2 id=\"msg\">សួស្ដីកម្ពុជា! 🇰🇭</h2>\n"
            "  <button onclick=\"sayHi()\">ចុចសាកល្បង</button>\n"
            "  <script>\n"
            "    function sayHi() {\n"
            "      console.log('Clicked at', new Date().toLocaleTimeString());\n"
            "      document.getElementById('msg').textContent = '🎉 កូដដំណើរការល្អ ១០០%!';\n"
            "    }\n"
            "  </script>\n"
            "</body>\n"
            "</html>\n"
            "```"
        )
    elif action == "demo_py":
        sample_md = (
            "🐍 **ឧទាហរណ៍កូដ Python គណនាស្វ៊ីត Fibonacci**\n\n"
            "```python\n"
            "def fib(n):\n"
            "    a, b = 0, 1\n"
            "    out = []\n"
            "    for _ in range(n):\n"
            "        out.append(a)\n"
            "        a, b = b, a + b\n"
            "    return out\n\n"
            "print('សួស្ដី Python Sandbox:', fib(8))\n"
            "```"
        )
    else:
        return True

    bundle = extract_and_bundle_code(sample_md)
    sandbox_url = build_sandbox_url(bundle, bot=bot, chat_id=chat_id, reply_to_message_id=message_id)
    btn = build_sandbox_button(bundle, sandbox_url)
    chunks = _cf.format_code_message_chunks(sample_md, max_chars=3900)
    for idx, ch in enumerate(chunks):
        bot.send_message(
            chat_id,
            ch,
            reply_to_message_id=message_id if idx == 0 else None,
            reply_markup={"inline_keyboard": [[btn]]} if idx == len(chunks) - 1 else None,
            parse_mode="HTML",
        )
    return True


def get_code_sandbox_html() -> str:
    """
    Returns the mobile-friendly Interactive Code Sandbox Mini App (`/code-sandbox`):
    - Strictly isolated `<iframe sandbox="allow-scripts" referrerpolicy="no-referrer">`
    - Lazy Pyodide v0.27.2 WASM loader (triggered ONLY on Run click)
    - Noto Sans Khmer + Khmer OS Battambang + Khmer OS Siemreap crisp fonts
    """
    return """<!DOCTYPE html>
<html lang="km">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
  <title>Code Sandbox • Telegram Mini App</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;600&family=Noto+Sans+Khmer:wght@400;600;700&display=swap" rel="stylesheet">
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    :root {
      --bg: #0f172a;
      --surface: #1e293b;
      --surface-2: #0b1220;
      --border: #334155;
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-2: #22c55e;
      --warn: #f59e0b;
      --danger: #ef4444;
      --font-ui: 'Noto Sans Khmer', 'Khmer OS Battambang', 'Khmer OS Siemreap', system-ui, sans-serif;
      --font-code: 'JetBrains Mono', 'Noto Sans Khmer', 'Khmer OS Battambang', 'Khmer OS Siemreap', monospace, sans-serif;
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0;
      padding: 0;
      width: 100%;
      height: var(--tg-viewport-stable-height, 100dvh);
      background: var(--bg);
      color: var(--text);
      font-family: var(--font-ui);
      overflow: hidden;
    }
    .app-shell {
      height: var(--tg-viewport-stable-height, 100dvh);
      display: flex;
      flex-direction: column;
      padding-bottom: env(safe-area-inset-bottom, 0px);
    }
    .top-bar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding: 10px 12px;
      background: var(--surface);
      border-bottom: 1px solid var(--border);
      flex-shrink: 0;
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 8px;
      min-width: 0;
    }
    .brand-title {
      font-weight: 700;
      font-size: 14px;
      white-space: nowrap;
    }
    .lang-pill {
      background: rgba(56, 189, 248, 0.16);
      color: var(--accent);
      border: 1px solid rgba(56, 189, 248, 0.35);
      border-radius: 999px;
      padding: 2px 9px;
      font-size: 11px;
      font-weight: 600;
      text-transform: uppercase;
    }
    .btn-close {
      background: rgba(239, 68, 68, 0.18);
      color: #fecaca;
      border: 1px solid rgba(239, 68, 68, 0.45);
      border-radius: 8px;
      padding: 6px 11px;
      font-family: var(--font-ui);
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
      flex-shrink: 0;
    }
    .tabs-bar {
      display: flex;
      gap: 6px;
      padding: 8px 10px;
      background: var(--surface-2);
      border-bottom: 1px solid var(--border);
      flex-shrink: 0;
    }
    .tab-btn {
      flex: 1;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--muted);
      border-radius: 8px;
      padding: 8px 6px;
      font-family: var(--font-ui);
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
      white-space: nowrap;
    }
    .tab-btn.active {
      background: var(--accent);
      color: #082f49;
      border-color: var(--accent);
    }
    .panels {
      flex: 1;
      min-height: 0;
      display: flex;
      flex-direction: column;
      overflow: hidden;
    }
    .panel {
      display: none;
      flex: 1;
      min-height: 0;
      flex-direction: column;
      padding: 10px;
      gap: 8px;
      overflow: hidden;
    }
    .panel.active {
      display: flex;
    }
    .toolbar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 6px;
      flex-shrink: 0;
    }
    .btn, .select-lang {
      background: var(--surface);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 6px 10px;
      font-family: var(--font-ui);
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
    }
    .btn-primary {
      background: var(--accent-2);
      color: #052e16;
      border-color: var(--accent-2);
    }
    .btn-accent {
      background: var(--accent);
      color: #082f49;
      border-color: var(--accent);
    }
    .code-editor {
      flex: 1;
      min-height: 0;
      width: 100%;
      resize: none;
      background: #020617;
      color: #e2e8f0;
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px;
      font-family: var(--font-code);
      font-size: 13.5px;
      line-height: 1.65;
      tab-size: 2;
      outline: none;
      overflow: auto;
      -webkit-font-smoothing: antialiased;
    }
    .preview-stage {
      flex: 1;
      min-height: 0;
      display: flex;
      justify-content: center;
      background: #020617;
      border: 1px solid var(--border);
      border-radius: 10px;
      overflow: auto;
      padding: 6px;
    }
    .preview-frame {
      width: 100%;
      height: 100%;
      border: none;
      border-radius: 8px;
      background: #ffffff;
      transition: width 0.2s ease;
    }
    .preview-frame.mobile-view {
      width: 390px;
      max-width: 100%;
      box-shadow: 0 0 0 2px #334155;
    }
    .console-box {
      height: 135px;
      min-height: 90px;
      flex-shrink: 0;
      background: #020617;
      border: 1px solid var(--border);
      border-radius: 10px;
      display: flex;
      flex-direction: column;
      overflow: hidden;
    }
    .console-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 4px 10px;
      background: var(--surface);
      border-bottom: 1px solid var(--border);
      font-size: 11px;
      color: var(--muted);
    }
    .console-log-list {
      flex: 1;
      overflow: auto;
      padding: 6px 10px;
      font-family: var(--font-code);
      font-size: 12px;
      line-height: 1.45;
    }
    .log-row { margin-bottom: 3px; word-break: break-word; }
    .log-row.warn { color: var(--warn); }
    .log-row.error { color: #fca5a5; }
    .py-split {
      flex: 1;
      min-height: 0;
      display: flex;
      flex-direction: column;
      gap: 8px;
      overflow: hidden;
    }
    .stdin-box {
      height: 76px;
      flex-shrink: 0;
      width: 100%;
      resize: none;
      background: #020617;
      color: #e2e8f0;
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 8px 10px;
      font-family: var(--font-code);
      font-size: 12.5px;
      outline: none;
    }
    .py-output {
      flex: 1;
      min-height: 0;
      background: #020617;
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 10px;
      overflow: auto;
      font-family: var(--font-code);
      font-size: 13px;
      line-height: 1.55;
      white-space: pre-wrap;
      word-break: break-word;
    }
    .py-banner {
      padding: 8px 10px;
      border-radius: 8px;
      font-size: 12px;
      background: rgba(245, 158, 11, 0.14);
      border: 1px solid rgba(245, 158, 11, 0.45);
      color: #fde68a;
      display: none;
      flex-shrink: 0;
    }
    .status-toast {
      font-size: 11px;
      color: var(--muted);
      margin-left: auto;
    }
  </style>
</head>
<body>
  <div class="app-shell">
    <div class="top-bar">
      <div class="brand">
        <span class="brand-title">💻 Code Sandbox</span>
        <span id="lang-badge" class="lang-pill">HTML</span>
      </div>
      <button id="btn-close-app" class="btn-close" type="button">✕ បិទ</button>
    </div>

    <div class="tabs-bar">
      <button id="tab-code" class="tab-btn active" type="button">📝 កូដ</button>
      <button id="tab-preview" class="tab-btn" type="button">▶️ លទ្ធផល</button>
      <button id="tab-python" class="tab-btn" type="button">🐍 Python</button>
    </div>

    <div class="panels">
      <!-- Tab 1: Editor / Viewer -->
      <section id="panel-code" class="panel active">
        <div class="toolbar">
          <select id="lang-select" class="select-lang" aria-label="Language">
            <option value="html">HTML</option>
            <option value="css">CSS</option>
            <option value="javascript">JavaScript</option>
            <option value="python">Python</option>
            <option value="java">Java</option>
            <option value="sql">SQL</option>
            <option value="json">JSON</option>
            <option value="cpp">C++</option>
            <option value="bash">Bash</option>
            <option value="text">Plain Text</option>
          </select>
          <button id="btn-copy" class="btn" type="button">📋 Copy</button>
          <button id="btn-download" class="btn" type="button">💾 Download</button>
          <button id="btn-insert-demo" class="btn" type="button">➕ បញ្ចូលទម្រង់ HTML Demo</button>
          <button id="btn-quick-run" class="btn btn-primary" type="button">▶️ រត់កូដ</button>
          <span id="editor-status" class="status-toast"></span>
        </div>
        <textarea id="code-editor" class="code-editor" spellcheck="false" placeholder="សរសេរ ឬ Paste កូដនៅទីនេះ..."></textarea>
      </section>

      <!-- Tab 2: HTML / CSS / JS Live Preview -->
      <section id="panel-preview" class="panel">
        <div class="toolbar">
          <button id="btn-vp-mobile" class="btn btn-accent" type="button">📱 ទូរសព្ទ</button>
          <button id="btn-vp-pc" class="btn" type="button">🖥️ PC</button>
          <button id="btn-rerun-web" class="btn btn-primary" type="button">🔄 រត់ម្ដងទៀត</button>
          <span class="status-toast">Sandbox Isolated</span>
        </div>
        <div class="preview-stage">
          <iframe id="preview-frame" class="preview-frame mobile-view" sandbox="allow-scripts" referrerpolicy="no-referrer"></iframe>
        </div>
        <div class="console-box">
          <div class="console-head">
            <span>🖥️ Console (log / warn / error)</span>
            <button id="btn-clear-console" class="btn" style="padding:2px 8px;font-size:11px;" type="button">Clear</button>
          </div>
          <div id="console-log-list" class="console-log-list"></div>
        </div>
      </section>

      <!-- Tab 3: Python WASM Runner (Lazy Pyodide) -->
      <section id="panel-python" class="panel">
        <div class="toolbar">
          <button id="btn-run-py" class="btn btn-primary" type="button">▶️ រត់ Python</button>
          <button id="btn-clear-py" class="btn" type="button">Clear</button>
          <span id="py-status" class="status-toast">Lazy Pyodide (ចុច Run ទើបផ្ទុក)</span>
        </div>
        <div id="py-desktop-warn" class="py-banner"></div>
        <div class="py-split">
          <textarea id="py-stdin" class="stdin-box" placeholder="Stdin / Input (មួយជួរសម្រាប់ input() នីមួយៗ)..."></textarea>
          <div id="py-output" class="py-output">ចុច «▶️ រត់ Python» ដើម្បីដំណើរការកូដ Python នៅលើ Browser របស់អ្នក។</div>
        </div>
      </section>
    </div>
  </div>

  <script>
    (function() {
      try {
        if (window.Telegram && window.Telegram.WebApp) {
          window.Telegram.WebApp.ready();
          window.Telegram.WebApp.expand();
        }
      } catch (e) {}

      var EXT_MAP = {
        html: '.html', css: '.css', javascript: '.js', typescript: '.ts',
        python: '.py', java: '.java', sql: '.sql', json: '.json',
        cpp: '.cpp', bash: '.sh', text: '.txt'
      };
      var DESKTOP_ONLY_PY_RE = /(?:^|\\n)\\s*(?:import|from)\\s+(?:tkinter|flask|django|pygame|pyautogui|cv2)\\b/;

      var editorEl = document.getElementById('code-editor');
      var langSelect = document.getElementById('lang-select');
      var langBadge = document.getElementById('lang-badge');
      var editorStatus = document.getElementById('editor-status');
      var previewFrame = document.getElementById('preview-frame');
      var consoleList = document.getElementById('console-log-list');
      var pyStdinEl = document.getElementById('py-stdin');
      var pyOutputEl = document.getElementById('py-output');
      var pyStatusEl = document.getElementById('py-status');
      var pyWarnEl = document.getElementById('py-desktop-warn');

      var activeRunNonce = '';
      var loadedBundledHtml = '';
      var pyodideInstance = null;
      var pyodideLoadPromise = null;

      function setStatus(msg) {
        if (editorStatus) editorStatus.textContent = msg || '';
      }

      function syncLangUI(lang) {
        var clean = String(lang || 'html').toLowerCase();
        if (langSelect) {
          var found = false;
          for (var i = 0; i < langSelect.options.length; i++) {
            if (langSelect.options[i].value === clean) { found = true; break; }
          }
          langSelect.value = found ? clean : 'text';
        }
        if (langBadge) langBadge.textContent = clean.toUpperCase();
      }

      function switchTab(name) {
        var map = {
          code: ['tab-code', 'panel-code'],
          preview: ['tab-preview', 'panel-preview'],
          python: ['tab-python', 'panel-python']
        };
        Object.keys(map).forEach(function(k) {
          var pair = map[k];
          var b = document.getElementById(pair[0]);
          var p = document.getElementById(pair[1]);
          if (b) b.classList.toggle('active', k === name);
          if (p) p.classList.toggle('active', k === name);
        });
      }

      function appendConsole(level, text) {
        if (!consoleList) return;
        var row = document.createElement('div');
        row.className = 'log-row ' + (level || 'log');
        row.textContent = '[' + (level || 'log').toUpperCase() + '] ' + String(text || '');
        consoleList.appendChild(row);
        consoleList.scrollTop = consoleList.scrollHeight;
      }

      function buildSandboxSrcdoc(codeStr, lang, nonce) {
        var src = String(codeStr || '');
        var wrapped = src;
        if (lang === 'css') {
          wrapped = '<!DOCTYPE html><html lang="km"><head><meta charset="UTF-8"><style>' + src + '</style></head>' +
            '<body><div class="card container" id="app"><h2>CSS Demo Card</h2><p>អត្ថបទសាកល្បងជាភាសាខ្មែរ</p><button>Button</button></div></body></html>';
        } else if (lang === 'javascript') {
          wrapped = '<!DOCTYPE html><html lang="km"><head><meta charset="UTF-8"></head>' +
            '<body><div id="app"></div><script>' + src + '<\\/script></body></html>';
        }

        var bridgeScript =
          '<script>(function(){var N="' + nonce + '";' +
          'function send(lv,args){try{var txt=[];for(var i=0;i<args.length;i++){var a=args[i];' +
          'txt.push(typeof a==="object"?JSON.stringify(a):String(a));}' +
          'parent.postMessage({csNonce:N,level:lv,msg:txt.join(" ")},"*");}catch(e){}}' +
          'var _log=console.log,_warn=console.warn,_err=console.error;' +
          'console.log=function(){send("log",arguments);if(_log)_log.apply(console,arguments);};' +
          'console.warn=function(){send("warn",arguments);if(_warn)_warn.apply(console,arguments);};' +
          'console.error=function(){send("error",arguments);if(_err)_err.apply(console,arguments);};' +
          'window.onerror=function(m,u,l){send("error",[m+" (line "+l+")"]);};' +
          '})();<\\/script>';

        var khmerHeadInject = '';
        if (wrapped.toLowerCase().indexOf('charset') === -1) {
          khmerHeadInject += '<meta charset="UTF-8">';
        }
        if (wrapped.toLowerCase().indexOf('noto sans khmer') === -1) {
          khmerHeadInject +=
            '<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+Khmer:wght@400;600;700&display=swap" rel="stylesheet">' +
            '<style>html,body,button,input,textarea,select{font-family:"Noto Sans Khmer","Khmer OS Battambang","Khmer OS Siemreap",sans-serif;}</style>';
        }

        var headPayload = khmerHeadInject + bridgeScript;
        if (/<head[^>]*>/i.test(wrapped)) {
          return wrapped.replace(/<head[^>]*>/i, function(m) { return m + headPayload; });
        }
        if (/<html[^>]*>/i.test(wrapped)) {
          return wrapped.replace(/<html[^>]*>/i, function(m) { return m + '<head>' + headPayload + '</head>'; });
        }
        return '<!DOCTYPE html><html lang="km"><head>' + headPayload + '</head><body>' + wrapped + '</body></html>';
      }

      function runWebPreview() {
        if (!previewFrame) return;
        if (consoleList) consoleList.innerHTML = '';
        activeRunNonce = Math.random().toString(36).slice(2) + Date.now().toString(36);
        var lang = langSelect ? langSelect.value : 'html';
        var raw = editorEl ? editorEl.value : '';
        if (lang === 'html' && !raw.trim() && loadedBundledHtml) raw = loadedBundledHtml;
        previewFrame.srcdoc = buildSandboxSrcdoc(raw, lang, activeRunNonce);
        switchTab('preview');
      }

      window.addEventListener('message', function(ev) {
        if (!previewFrame || ev.source !== previewFrame.contentWindow) return;
        var d = ev.data;
        if (!d || d.csNonce !== activeRunNonce) return;
        appendConsole(d.level || 'log', d.msg || '');
      });

      function ensurePyodideLoaded() {
        if (pyodideInstance) return Promise.resolve(pyodideInstance);
        if (pyodideLoadPromise) return pyodideLoadPromise;

        pyodideLoadPromise = new Promise(function(resolve, reject) {
          if (pyStatusEl) pyStatusEl.textContent = '⏳ កំពុងផ្ទុក Pyodide WASM (~10MB)...';
          var done = function() {
            if (typeof window.loadPyodide !== 'function') {
              reject(new Error('loadPyodide unavailable'));
              return;
            }
            if (pyStatusEl) pyStatusEl.textContent = '⏳ កំពុងរៀបចំ Python Runtime...';
            window.loadPyodide({ indexURL: 'https://cdn.jsdelivr.net/pyodide/v0.27.2/full/' })
              .then(function(py) {
                pyodideInstance = py;
                if (pyStatusEl) pyStatusEl.textContent = '✅ Python WASM រួចរាល់';
                resolve(py);
              })
              .catch(reject);
          };
          if (typeof window.loadPyodide === 'function') {
            done();
            return;
          }
          var s = document.createElement('script');
          s.src = 'https://cdn.jsdelivr.net/pyodide/v0.27.2/full/pyodide.js';
          s.onload = done;
          s.onerror = function() { reject(new Error('មិនអាចទាញយក Pyodide CDN បានទេ')); };
          document.body.appendChild(s);
        }).catch(function(err) {
          pyodideLoadPromise = null;
          throw err;
        });
        return pyodideLoadPromise;
      }

      async function runPythonCode() {
        switchTab('python');
        var code = editorEl ? editorEl.value : '';
        if (pyWarnEl) {
          if (DESKTOP_ONLY_PY_RE.test(code)) {
            pyWarnEl.style.display = 'block';
            pyWarnEl.textContent = '⚠️ កូដនេះប្រើ Library សម្រាប់កុំព្យូទ័រ (tkinter / flask / django / pygame / pyautogui / cv2) ដែលមិនអាចបើក UI/Server លើ Browser បានទេ — សូមចុច «💾 Download (.py)» ដើម្បីរត់លើ PC របស់អ្នក!';
          } else {
            pyWarnEl.style.display = 'none';
            pyWarnEl.textContent = '';
          }
        }
        if (!code.trim()) {
          if (pyOutputEl) pyOutputEl.textContent = 'សូមបញ្ចូលកូដ Python ក្នុង Tab «📝 កូដ» ជាមុនសិន។';
          return;
        }
        if (pyOutputEl) {
          pyOutputEl.style.color = '#e2e8f0';
          pyOutputEl.textContent = '⏳ កំពុងរៀបចំ Python Sandbox...';
        }
        try {
          var py = await ensurePyodideLoaded();
          if (pyStatusEl) pyStatusEl.textContent = '⚡ កំពុងដំណើរការកូដ...';
          var stdinLines = (pyStdinEl ? pyStdinEl.value : '').split(/\\r?\\n/);
          py.globals.set('__cs_stdin_lines', stdinLines);
          py.globals.set('__cs_user_code', code);
          var runnerPy = [
            'import builtins, io, sys, traceback',
            '_buf_out = io.StringIO()',
            '_buf_err = io.StringIO()',
            '_old_out, _old_err, _old_in = sys.stdout, sys.stderr, builtins.input',
            '_lines = list(__cs_stdin_lines)',
            '_idx = [0]',
            'def _cs_input(prompt=""):',
            '    if prompt:',
            '        _buf_out.write(str(prompt))',
            '    val = _lines[_idx[0]] if _idx[0] < len(_lines) else ""',
            '    _idx[0] += 1',
            '    return val',
            'sys.stdout = _buf_out',
            'sys.stderr = _buf_err',
            'builtins.input = _cs_input',
            'try:',
            '    exec(compile(__cs_user_code, "sandbox.py", "exec"), {"__name__": "__main__"})',
            'except Exception:',
            '    traceback.print_exc(file=_buf_err)',
            'finally:',
            '    sys.stdout = _old_out',
            '    sys.stderr = _old_err',
            '    builtins.input = _old_in',
            '__cs_result = (_buf_out.getvalue(), _buf_err.getvalue())'
          ].join('\\n');
          await py.runPythonAsync(runnerPy);
          var resProxy = py.globals.get('__cs_result');
          var resJs = resProxy.toJs ? resProxy.toJs() : resProxy;
          var outText = String(resJs[0] || '');
          var errText = String(resJs[1] || '');
          if (pyOutputEl) {
            if (errText) {
              pyOutputEl.style.color = '#fca5a5';
              pyOutputEl.textContent = (outText ? outText + '\\n' : '') + errText;
            } else {
              pyOutputEl.style.color = '#e2e8f0';
              pyOutputEl.textContent = outText || '(បានដំណើរការចប់ — គ្មានអត្ថបទបោះពុម្ព stdout)';
            }
          }
          if (pyStatusEl) pyStatusEl.textContent = errText ? '❌ មាន Error' : '✅ ជោគជ័យ';
        } catch (err) {
          if (pyOutputEl) {
            pyOutputEl.style.color = '#fca5a5';
            pyOutputEl.textContent = '❌ Error: ' + String(err && err.message ? err.message : err);
          }
          if (pyStatusEl) pyStatusEl.textContent = '❌ បរាជ័យ';
        }
      }

      async function decodeZlibToken(b64u) {
        var b64 = String(b64u || '').replace(/-/g, '+').replace(/_/g, '/');
        while (b64.length % 4) b64 += '=';
        var bin = atob(b64);
        var bytes = new Uint8Array(bin.length);
        for (var i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        if (typeof DecompressionStream === 'function') {
          var ds = new DecompressionStream('deflate');
          var writer = ds.writable.getWriter();
          writer.write(bytes);
          writer.close();
          var outBuf = await new Response(ds.readable).arrayBuffer();
          return JSON.parse(new TextDecoder('utf-8').decode(outBuf));
        }
        // Fallback CDN inflate for older WebViews
        await new Promise(function(resolve, reject) {
          if (window.fflate) return resolve();
          var s = document.createElement('script');
          s.src = 'https://cdn.jsdelivr.net/npm/fflate@0.8.2/umd/index.js';
          s.onload = resolve;
          s.onerror = reject;
          document.body.appendChild(s);
        });
        var inflated = window.fflate.unzlibSync(bytes);
        return JSON.parse(new TextDecoder('utf-8').decode(inflated));
      }

      async function loadInitialPayload() {
        var hash = String(window.location.hash || '');
        var params = new URLSearchParams(window.location.search || '');
        try {
          if (hash.indexOf('z=') !== -1) {
            var zRaw = hash.replace(/^#/, '').split('&').filter(function(p) { return p.indexOf('z=') === 0; })[0];
            if (zRaw) {
              var obj = await decodeZlibToken(decodeURIComponent(zRaw.slice(2)));
              if (obj && obj.c !== undefined) {
                loadedBundledHtml = obj.w || '';
                if (editorEl) editorEl.value = obj.c;
                syncLangUI(obj.l || 'html');
                if ((obj.l === 'html' || obj.l === 'css' || obj.l === 'javascript') && obj.c.trim()) {
                  runWebPreview();
                } else if (obj.l === 'python') {
                  switchTab('python');
                }
                return;
              }
            }
          }

          var sid = params.get('sid');
          var fid = params.get('fid');
          var sig = params.get('sig');
          var lang = params.get('lang') || 'text';
          if (sid || (fid && sig)) {
            setStatus('⏳ កំពុងទាញយកកូដ...');
            var apiUrl = sid
              ? ('/api/code-sandbox/raw?sid=' + encodeURIComponent(sid))
              : ('/api/code-sandbox/raw?fid=' + encodeURIComponent(fid) + '&lang=' + encodeURIComponent(lang) + '&sig=' + encodeURIComponent(sig));
            var resp = await fetch(apiUrl, { cache: 'no-store' });
            var data = await resp.json();
            if (data && data.ok) {
              loadedBundledHtml = data.bundled_html || '';
              if (editorEl) editorEl.value = data.code || '';
              syncLangUI(data.lang || lang);
              setStatus('✅ រួចរាល់');
              if (data.lang === 'html' || data.lang === 'css' || data.lang === 'javascript') {
                runWebPreview();
              } else if (data.lang === 'python') {
                switchTab('python');
              }
              return;
            }
            setStatus('⚠️ មិនអាចទាញយកកូដបានទេ');
          }
        } catch (err) {
          setStatus('⚠️ Decode Error');
        }
        syncLangUI('html');
      }

      document.getElementById('tab-code').addEventListener('click', function() { switchTab('code'); });
      document.getElementById('tab-preview').addEventListener('click', function() { runWebPreview(); });
      document.getElementById('tab-python').addEventListener('click', function() { switchTab('python'); });

      document.getElementById('btn-close-app').addEventListener('click', function() {
        try {
          if (window.Telegram && window.Telegram.WebApp) {
            window.Telegram.WebApp.close();
            return;
          }
        } catch (e) {}
        try { window.close(); } catch (e) {}
      });

      if (langSelect) {
        langSelect.addEventListener('change', function() {
          syncLangUI(langSelect.value);
        });
      }
      if (editorEl) {
        editorEl.addEventListener('keydown', function(ev) {
          if (ev.key === 'Tab') {
            ev.preventDefault();
            var start = editorEl.selectionStart;
            var end = editorEl.selectionEnd;
            editorEl.value = editorEl.value.substring(0, start) + '  ' + editorEl.value.substring(end);
            editorEl.selectionStart = editorEl.selectionEnd = start + 2;
          }
        });
      }

      document.getElementById('btn-copy').addEventListener('click', async function() {
        var val = editorEl ? editorEl.value : '';
        try {
          await navigator.clipboard.writeText(val);
          setStatus('✅ បាន Copy!');
        } catch (e) {
          if (editorEl) { editorEl.select(); document.execCommand('copy'); }
          setStatus('✅ បាន Copy!');
        }
      });

      document.getElementById('btn-download').addEventListener('click', function() {
        var lang = langSelect ? langSelect.value : 'text';
        var ext = EXT_MAP[lang] || '.txt';
        var fname = (lang === 'html') ? 'index.html' : ((lang === 'python') ? 'main.py' : ('code' + ext));
        var blob = new Blob([editorEl ? editorEl.value : ''], { type: 'text/plain;charset=utf-8' });
        var a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = fname;
        document.body.appendChild(a);
        a.click();
        setTimeout(function() { URL.revokeObjectURL(a.href); a.remove(); }, 250);
      });

      document.getElementById('btn-insert-demo').addEventListener('click', function() {
        var cur = editorEl ? editorEl.value.trim() : '';
        var lang = langSelect ? langSelect.value : 'html';
        if (lang === 'css' && cur) {
          editorEl.value = '<!DOCTYPE html>\\n<html lang="km">\\n<head>\\n  <meta charset="UTF-8">\\n  <style>\\n' + cur + '\\n  </style>\\n</head>\\n<body>\\n  <div class="card container" id="app">\\n    <h2>សាកល្បង CSS ជាភាសាខ្មែរ</h2>\\n    <button>ចុចទីនេះ</button>\\n  </div>\\n</body>\\n</html>';
        } else if (lang === 'javascript' && cur) {
          editorEl.value = '<!DOCTYPE html>\\n<html lang="km">\\n<head><meta charset="UTF-8"></head>\\n<body>\\n  <div id="app"></div>\\n  <script>\\n' + cur + '\\n  <\\/script>\\n</body>\\n</html>';
        } else {
          editorEl.value = '<!DOCTYPE html>\\n<html lang="km">\\n<head>\\n  <meta charset="UTF-8">\\n  <title>Demo Mini App</title>\\n  <style>\\n    body { font-family: "Noto Sans Khmer", sans-serif; padding: 24px; background: #0f172a; color: #f8fafc; }\\n    button { padding: 10px 18px; border-radius: 8px; border: none; background: #38bdf8; color: #082f49; font-weight: 700; cursor: pointer; }\\n  </style>\\n</head>\\n<body>\\n  <h2 id="title">សួស្ដី Code Sandbox! 🇰🇭</h2>\\n  <button onclick="demoAction()">ចុចសាកល្បង</button>\\n  <script>\\n    function demoAction() {\\n      console.log("Demo button clicked!");\\n      document.getElementById("title").textContent = "✅ ដំណើរការល្អ!";\\n    }\\n  <\\/script>\\n</body>\\n</html>';
        }
        syncLangUI('html');
        setStatus('✅ បញ្ចូល HTML Demo រួចរាល់');
      });

      document.getElementById('btn-quick-run').addEventListener('click', function() {
        var lang = langSelect ? langSelect.value : 'html';
        if (lang === 'python') {
          runPythonCode();
        } else {
          runWebPreview();
        }
      });

      document.getElementById('btn-vp-mobile').addEventListener('click', function() {
        if (previewFrame) previewFrame.classList.add('mobile-view');
        document.getElementById('btn-vp-mobile').classList.add('btn-accent');
        document.getElementById('btn-vp-pc').classList.remove('btn-accent');
      });
      document.getElementById('btn-vp-pc').addEventListener('click', function() {
        if (previewFrame) previewFrame.classList.remove('mobile-view');
        document.getElementById('btn-vp-pc').classList.add('btn-accent');
        document.getElementById('btn-vp-mobile').classList.remove('btn-accent');
      });
      document.getElementById('btn-rerun-web').addEventListener('click', runWebPreview);
      document.getElementById('btn-clear-console').addEventListener('click', function() {
        if (consoleList) consoleList.innerHTML = '';
      });
      document.getElementById('btn-run-py').addEventListener('click', runPythonCode);
      document.getElementById('btn-clear-py').addEventListener('click', function() {
        if (pyOutputEl) {
          pyOutputEl.style.color = '#e2e8f0';
          pyOutputEl.textContent = '';
        }
      });

      loadInitialPayload();
    })();
  </script>
</body>
</html>
"""
