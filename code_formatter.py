"""
code_formatter.py - Standardized Telegram Native Syntax-Highlighted Code Formatter
--------------------------------------------------------------------------------
Converts Markdown fenced code blocks (```lang ... ```) in AI responses into clean,
parse-safe Telegram HTML:

    <pre><code class="language-{normalized_lang}">{html.escape(code)}</code></pre>

Guarantees:
1. Stdlib-only (`re`, `html`, `json`): zero cold-start or bundle-size overhead.
2. Normalizes language tags (`py` -> `python`, `js` -> `javascript`, `htm` -> `html`,
   `sh` -> `bash`, etc.) and auto-guesses unlabeled code blocks (`<!DOCTYPE html>`,
   `def `/`import `, `public class`, SQL, JSON).
3. Strictly HTML-escapes `<`, `>`, `&` both inside code blocks and in surrounding prose
   so raw HTML/JS code never triggers Telegram HTML parse errors or disappears.
4. Splits messages > 3900 characters cleanly at line boundaries while closing and
   re-opening `<pre><code class="language-...">...</code></pre>` across chunks,
   never cutting inside an HTML entity or tag.
5. Keeps copyable HTML free of injected `telegram-web-app.js` unless explicitly
   requested for a Telegram Mini App.
"""

from __future__ import annotations

import html
import json
import re
from typing import Dict, List, Optional, Tuple


DEFAULT_MAX_TELEGRAM_HTML_CHARS = 3900

LANG_ALIASES: Dict[str, str] = {
    "py": "python",
    "py3": "python",
    "python3": "python",
    "python": "python",
    "js": "javascript",
    "mjs": "javascript",
    "cjs": "javascript",
    "node": "javascript",
    "nodejs": "javascript",
    "javascript": "javascript",
    "ts": "typescript",
    "typescript": "typescript",
    "jsx": "jsx",
    "tsx": "tsx",
    "htm": "html",
    "xhtml": "html",
    "html": "html",
    "css": "css",
    "scss": "scss",
    "sass": "scss",
    "less": "css",
    "sh": "bash",
    "shell": "bash",
    "zsh": "bash",
    "bash": "bash",
    "ps1": "powershell",
    "powershell": "powershell",
    "cmd": "batch",
    "bat": "batch",
    "c++": "cpp",
    "cc": "cpp",
    "cxx": "cpp",
    "cpp": "cpp",
    "c": "c",
    "cs": "csharp",
    "c#": "csharp",
    "csharp": "csharp",
    "java": "java",
    "kt": "kotlin",
    "kotlin": "kotlin",
    "go": "go",
    "golang": "go",
    "rs": "rust",
    "rust": "rust",
    "rb": "ruby",
    "ruby": "ruby",
    "php": "php",
    "sql": "sql",
    "mysql": "sql",
    "postgres": "sql",
    "postgresql": "sql",
    "sqlite": "sql",
    "plsql": "sql",
    "tsql": "sql",
    "json": "json",
    "jsonc": "json",
    "json5": "json",
    "yml": "yaml",
    "yaml": "yaml",
    "xml": "xml",
    "svg": "xml",
    "md": "markdown",
    "markdown": "markdown",
    "dart": "dart",
    "swift": "swift",
    "r": "r",
    "lua": "lua",
    "dockerfile": "dockerfile",
    "docker": "dockerfile",
    "toml": "toml",
    "ini": "ini",
    "txt": "text",
    "text": "text",
    "plaintext": "text",
    "plain": "text",
}

_FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}```([a-zA-Z0-9_+\-\.#]*)[ \t]*$")
_FENCE_CLOSE_RE = re.compile(r"^[ \t]{0,3}```[ \t]*$")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")

_TG_SDK_SCRIPT_TAG_RE = re.compile(
    r'\s*<script[^>]+src=["\']https?://telegram\.org/js/telegram-web-app\.js["\'][^>]*>\s*</script>\s*',
    re.IGNORECASE,
)
_TG_AUTO_EXPAND_SCRIPT_RE = re.compile(
    r'\s*<script>\s*\(function\(\)\{try\{if\(window\.Telegram&&window\.Telegram\.WebApp\)\{'
    r'window\.Telegram\.WebApp\.ready\(\);window\.Telegram\.WebApp\.expand\(\);'
    r'\}\}catch\(e\)\{\}\}\)\(\);\s*</script>\s*',
    re.IGNORECASE,
)

_MINIAPP_INTENT_RE = re.compile(
    r"(?:telegram\s+mini\s*app|mini\s*app|web\s*app\s+telegram|telegram\.webapp|telegram-web-app\.js)",
    re.IGNORECASE,
)


def should_keep_tg_webapp_sdk(user_prompt: str = "") -> bool:
    """Returns True only when the user explicitly requested a Telegram Mini App / WebApp SDK."""
    return bool(_MINIAPP_INTENT_RE.search(user_prompt or ""))


def strip_unrequested_tg_webapp_sdk(code: str, keep_tg_sdk: bool = False) -> str:
    """Keeps copyable HTML clean unless user explicitly asked for a Telegram Mini App."""
    if not code or keep_tg_sdk:
        return code or ""
    cleaned = _TG_SDK_SCRIPT_TAG_RE.sub("\n", code)
    cleaned = _TG_AUTO_EXPAND_SCRIPT_RE.sub("\n", cleaned)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip("\n")


def guess_code_language(code: str) -> str:
    """Simple deterministic language heuristic when a fenced code block omits its language tag."""
    src = (code or "").strip()
    if not src:
        return "text"
    low = src.lower()

    if "<!doctype html" in low or ("<html" in low and ("</html>" in low or "<head" in low or "<body" in low)):
        return "html"
    if re.search(r"<(?:div|section|header|main|footer|form|button|table|script|style)\b", low) and "</" in low:
        return "html"

    if (src.startswith("{") and src.endswith("}")) or (src.startswith("[") and src.endswith("]")):
        try:
            json.loads(src)
            return "json"
        except Exception:
            pass

    if re.search(r"^\s*(?:public|private|final)?\s*class\s+\w+", src, re.MULTILINE) and (
        "System.out.print" in src or "public static void main" in src
    ):
        return "java"

    if re.search(r"^\s*(?:def\s+\w+\s*\(|from\s+[\w\.]+\s+import\s+|import\s+[\w\.]+|elif\s+.+:)", src, re.MULTILINE) or (
        "if __name__" in src or re.search(r"\bprint\s*\(", src) and ";" not in src[:120]
    ):
        return "python"

    if re.search(r"\b(?:SELECT\s+.+\s+FROM|CREATE\s+TABLE|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|ALTER\s+TABLE)\b", src, re.IGNORECASE | re.DOTALL):
        return "sql"

    if re.search(r"\b(?:function\s+\w+\s*\(|const\s+\w+\s*=|let\s+\w+\s*=|console\.log\s*\(|document\.|window\.)", src):
        return "javascript"

    if re.search(r"(?:^|\n)\s*(?:@media|@keyframes|html|body|[.#]?[a-zA-Z][\w\-]*)\s*\{[^}]*:[^}]+\}", src):
        return "css"

    if src.startswith("#!/bin/bash") or src.startswith("#!/bin/sh"):
        return "bash"

    return "text"


def normalize_language(raw_lang: Optional[str], code: str = "") -> str:
    """Normalizes a language tag to Telegram's standard `language-*` identifier."""
    token = (raw_lang or "").strip().lower()
    mapped = LANG_ALIASES.get(token)
    if mapped and mapped != "text":
        return mapped
    if not token or token in ("txt", "text", "plain", "plaintext", "code"):
        return guess_code_language(code)
    clean_slug = re.sub(r"[^a-z0-9_+\-]", "", token)
    return clean_slug or "text"


def has_fenced_code_block(text: str) -> bool:
    """Returns True if `text` contains at least one Markdown fenced code block."""
    if not text or "```" not in text:
        return False
    return bool(re.search(r"^[ \t]{0,3}```", text, re.MULTILINE))


def split_markdown_segments(text: str, keep_tg_sdk: bool = False) -> List[Dict[str, str]]:
    """
    Splits Markdown text into ordered `prose` and `code` segments using a line-state
    parser (handles nested text cleanly, normalizes language, and gracefully closes
    trailing unclosed fences).
    """
    if not text:
        return []

    segments: List[Dict[str, str]] = []
    prose_lines: List[str] = []
    code_lines: List[str] = []
    in_code = False
    raw_lang = ""

    def _flush_prose() -> None:
        if not prose_lines:
            return
        body = "\n".join(prose_lines)
        prose_lines.clear()
        if body:
            segments.append({"type": "prose", "text": body, "lang": ""})

    def _flush_code() -> None:
        raw_code = "\n".join(code_lines).strip("\n")
        code_lines.clear()
        if not raw_code.strip():
            return
        norm_lang = normalize_language(raw_lang, raw_code)
        if norm_lang == "html":
            raw_code = strip_unrequested_tg_webapp_sdk(raw_code, keep_tg_sdk=keep_tg_sdk)
        segments.append({"type": "code", "text": raw_code, "lang": norm_lang})

    for line in str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not in_code:
            m_open = _FENCE_OPEN_RE.match(line)
            if m_open:
                _flush_prose()
                in_code = True
                raw_lang = (m_open.group(1) or "").strip()
                continue
            prose_lines.append(line)
        else:
            if _FENCE_CLOSE_RE.match(line):
                in_code = False
                _flush_code()
                raw_lang = ""
                continue
            code_lines.append(line)

    if in_code and code_lines:
        _flush_code()
    else:
        _flush_prose()

    return segments


def _format_prose_line_html(line: str) -> str:
    """Safely converts one Markdown prose line into Telegram-valid HTML."""
    tokens: List[str] = []

    def _stash_code(m: re.Match) -> str:
        idx = len(tokens)
        tokens.append(f"<code>{html.escape(m.group(1), quote=False)}</code>")
        return f"\x00CODE{idx}\x00"

    masked = _INLINE_CODE_RE.sub(_stash_code, line)
    escaped = html.escape(masked, quote=False)

    # Convert Markdown heading prefixes (`# Title`) -> bold line
    m_hdr = re.match(r"^\s{0,3}#{1,6}\s+(.+?)\s*$", escaped)
    if m_hdr:
        inner = re.sub(r"\*\*(.+?)\*\*", r"\1", m_hdr.group(1))
        escaped = f"<b>{inner}</b>"
    else:
        # Bold `**text**` and `__text__`
        escaped = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped)
        escaped = re.sub(r"__(.+?)__", r"<b>\1</b>", escaped)
        # Single-line italic `*text*` (avoid bullet prefix `* item`)
        escaped = re.sub(r"(?<!\w)\*(?!\s)([^\*\n]+?)(?<!\s)\*(?!\w)", r"<i>\1</i>", escaped)

    def _unstash_code(m: re.Match) -> str:
        return tokens[int(m.group(1))]

    return re.sub(r"\x00CODE(\d+)\x00", _unstash_code, escaped)


def _split_raw_line_for_escaped_budget(raw_line: str, max_escaped_len: int) -> List[str]:
    """
    Splits an oversized raw line BEFORE `html.escape()` so HTML entities (`&lt;`, `&gt;`, `&amp;`)
    are never split mid-entity across chunks.
    """
    if len(html.escape(raw_line, quote=False)) <= max_escaped_len:
        return [raw_line]
    budget = max(80, max_escaped_len)
    out: List[str] = []
    cur: List[str] = []
    cur_esc_len = 0
    for ch in raw_line:
        ch_esc_len = len(html.escape(ch, quote=False))
        if cur_esc_len + ch_esc_len > budget and cur:
            out.append("".join(cur))
            cur = [ch]
            cur_esc_len = ch_esc_len
        else:
            cur.append(ch)
            cur_esc_len += ch_esc_len
    if cur:
        out.append("".join(cur))
    return out or [""]


def format_code_message_chunks(
    text: str,
    max_chars: int = DEFAULT_MAX_TELEGRAM_HTML_CHARS,
    keep_tg_sdk: bool = False,
) -> List[str]:
    """
    Converts Markdown text containing fenced code blocks into 1 or more Telegram HTML
    messages (`<= max_chars`), splitting strictly on line boundaries and keeping
    `<pre><code class="language-...">...</code></pre>` cleanly balanced in every chunk.
    """
    clean_input = (text or "").strip()
    if not clean_input:
        return []

    effective_max = max(500, min(4050, int(max_chars or DEFAULT_MAX_TELEGRAM_HTML_CHARS)))
    reserve_for_header = 32  # reserve space for optional `(ភាគ X/Y)` header if >1 chunk
    chunk_limit = max(400, effective_max - reserve_for_header)

    segments = split_markdown_segments(clean_input, keep_tg_sdk=keep_tg_sdk)
    if not segments:
        return [html.escape(clean_input, quote=False)[:chunk_limit]]

    chunks: List[str] = []
    cur_parts: List[str] = []
    cur_len = 0

    def _flush_chunk() -> None:
        nonlocal cur_parts, cur_len
        if cur_parts:
            built = "".join(cur_parts).strip("\n")
            if built:
                chunks.append(built)
        cur_parts = []
        cur_len = 0

    for seg_idx, seg in enumerate(segments):
        if seg["type"] == "prose":
            prose_lines = seg["text"].split("\n")
            # Separate adjacent prose cleanly from code block
            for line_idx, raw_ln in enumerate(prose_lines):
                formatted_ln = _format_prose_line_html(raw_ln)
                prefix = "\n" if cur_parts else ""
                if len(formatted_ln) > chunk_limit - 32:
                    # Oversized prose line -> flush and split cleanly by raw chars
                    for piece in _split_raw_line_for_escaped_budget(raw_ln, chunk_limit - 40):
                        piece_html = _format_prose_line_html(piece)
                        p_pref = "\n" if cur_parts else ""
                        if cur_len + len(p_pref) + len(piece_html) > chunk_limit and cur_parts:
                            _flush_chunk()
                            p_pref = ""
                        cur_parts.append(p_pref + piece_html)
                        cur_len += len(p_pref) + len(piece_html)
                else:
                    if cur_len + len(prefix) + len(formatted_ln) > chunk_limit and cur_parts:
                        _flush_chunk()
                        prefix = ""
                    cur_parts.append(prefix + formatted_ln)
                    cur_len += len(prefix) + len(formatted_ln)
            continue

        # Code block segment
        lang = seg["lang"] or "text"
        open_tag = f'<pre><code class="language-{html.escape(lang, quote=True)}">'
        close_tag = "</code></pre>"
        max_code_body = max(120, chunk_limit - len(open_tag) - len(close_tag) - 8)

        # Normalize raw code lines (split single super-long lines safely before escaping)
        safe_raw_lines: List[str] = []
        for raw_cln in seg["text"].split("\n"):
            if len(html.escape(raw_cln, quote=False)) > max_code_body:
                safe_raw_lines.extend(_split_raw_line_for_escaped_budget(raw_cln, max_code_body))
            else:
                safe_raw_lines.append(raw_cln)

        # Check if we need a fresh chunk before opening this code block
        first_esc = html.escape(safe_raw_lines[0], quote=False) if safe_raw_lines else ""
        sep_before = "\n" if cur_parts else ""
        min_needed = len(sep_before) + len(open_tag) + len(first_esc) + len(close_tag)
        if cur_parts and (cur_len + min_needed > chunk_limit):
            _flush_chunk()
            sep_before = ""

        # Start first code block piece in current chunk
        cur_parts.append(sep_before + open_tag)
        cur_len += len(sep_before) + len(open_tag)
        code_lines_in_chunk = 0

        for cln in safe_raw_lines:
            esc_line = html.escape(cln, quote=False)
            line_sep = "\n" if code_lines_in_chunk > 0 else ""
            projected = cur_len + len(line_sep) + len(esc_line) + len(close_tag)
            if projected > chunk_limit and code_lines_in_chunk > 0:
                cur_parts.append(close_tag)
                _flush_chunk()
                cur_parts.append(open_tag)
                cur_len = len(open_tag)
                line_sep = ""
                code_lines_in_chunk = 0

            cur_parts.append(line_sep + esc_line)
            cur_len += len(line_sep) + len(esc_line)
            code_lines_in_chunk += 1

        cur_parts.append(close_tag)
        cur_len += len(close_tag)

        # Visual newline spacing if another segment follows cleanly
        if seg_idx < len(segments) - 1 and cur_len + 1 <= chunk_limit:
            cur_parts.append("\n")
            cur_len += 1

    _flush_chunk()
    return chunks
