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

import ast
import html
import json
import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple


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

PROGRAMMING_LANG_SET = frozenset({
    "python", "html", "css", "javascript", "typescript", "jsx", "tsx",
    "java", "c", "cpp", "csharp", "sql", "php", "bash", "powershell",
    "batch", "json", "xml", "yaml", "go", "rust", "ruby", "kotlin",
    "swift", "dart", "r", "lua", "dockerfile", "toml", "ini",
})

_NON_CODE_FENCE_LANGS = frozenset({
    "latex", "tex", "math", "katex", "markdown", "md", "text", "plaintext", "plain",
})

_USER_CODE_INTENT_RE = re.compile(
    r"(?:សរសេរកូដ|កែកូដ|ជួសជុលកូដ|ជួយកែកូដ|ពិនិត្យកូដ|ពន្យល់កូដ|តេស្ដកូដ|"
    r"(?:សរសេរ|បង្កើត|កែ|ជួសជុល|ពន្យល់|រត់)\s*(?:កម្មវិធី|វេបសាយ|គេហទំព័រ|ហ្គេម|"
    r"(?:កូដ|ភាសា|script|program|code)?\s*(?:python|html|css|javascript|js|ts|typescript|"
    r"java|c\+\+|cpp|c#|csharp|sql|php|bash|shell|golang|go|rust|kotlin|swift|dart))\b|"
    r"\b(?:write|fix|debug|refactor|explain|run|create|build)\s+(?:[\w\-]+\s+){0,3}"
    r"(?:code|script|program|function|app|website|python|html|css|javascript|js|java|sql|c\+\+|cpp|php|bash)\b|"
    r"```(?:python|py|html|css|javascript|js|typescript|ts|java|c|cpp|csharp|cs|sql|php|bash|sh|json))",
    re.IGNORECASE,
)


def should_render_as_code_message(user_prompt: str = "", ai_text: str = "") -> bool:
    """
    Output & Input Routing Priority Guard:
    Returns True if `ai_text` contains any fenced programming language block
    (excluding `latex`/`math`/`text`) OR `user_prompt` explicitly asks to
    write/fix/explain/run code. Such answers MUST bypass KaTeX Image Renderer
    and route directly to `code_formatter.py` + `code_sandbox_plugin.py`.
    """
    if ai_text and "```" in ai_text:
        for seg in split_markdown_segments(ai_text):
            if seg.get("type") == "code":
                lang = (seg.get("lang") or "").strip().lower()
                if lang in PROGRAMMING_LANG_SET and lang not in _NON_CODE_FENCE_LANGS:
                    return True
    if user_prompt and _USER_CODE_INTENT_RE.search(user_prompt):
        return True
    return False


def _simplify_latex_tokens(expr: str) -> str:
    """Converts common inline LaTeX tokens into crisp readable Unicode text."""
    s = (expr or "").strip()
    if not s:
        return ""
    s = re.sub(r"\\(?:text|mathrm|mathbf|textbf|operatorname)\{([^{}]*)\}", r"\1", s)
    for _ in range(3):
        new_s = re.sub(
            r"\\frac\{([^{}]+)\}\{([^{}]+)\}",
            lambda m: f"{m.group(1).strip()}/{m.group(2).strip()}"
            if re.fullmatch(r"[A-Za-z0-9_()\+\-]+", m.group(1).strip())
            and re.fullmatch(r"[A-Za-z0-9_()\+\-]+", m.group(2).strip())
            else f"({m.group(1).strip()})/({m.group(2).strip()})",
            s,
        )
        if new_s == s:
            break
        s = new_s
    s = re.sub(r"\\sqrt\{([^{}]+)\}", lambda m: f"√({m.group(1).strip()})" if len(m.group(1).strip()) > 1 else f"√{m.group(1).strip()}", s)
    repls = (
        (r"\times", "×"),
        (r"\cdot", "·"),
        (r"\div", "÷"),
        (r"\leq", "≤"),
        (r"\le", "≤"),
        (r"\geq", "≥"),
        (r"\ge", "≥"),
        (r"\neq", "≠"),
        (r"\ne", "≠"),
        (r"\approx", "≈"),
        (r"\pm", "±"),
        (r"\infty", "∞"),
        (r"\pi", "π"),
        (r"\sum", "∑"),
        (r"\rightarrow", "→"),
        (r"\to", "→"),
        (r"\{", "{"),
        (r"\}", "}"),
    )
    for src, dst in repls:
        s = s.replace(src, dst)
    s = re.sub(r"\^\{?2\}?", "²", s)
    s = re.sub(r"\^\{?3\}?", "³", s)
    s = re.sub(r"\\[a-zA-Z]+", "", s)
    s = re.sub(r"[ \t]{2,}", " ", s).strip()
    return s


def clean_prose_inline_latex(line: str) -> str:
    """
    Sanitizes small inline/display LaTeX snippets in prose OUTSIDE code fences
    (e.g. `\\$n$`, `$n + 1$`, `$S = n \\times (n + 1) / 2$`) into crisp inline
    `<code>...</code>` or Unicode text so raw `$` never clutters code explanations.
    NEVER runs on `<pre><code>` blocks (preserves `$HOME`, `${total}`, `$count`).
    """
    if not line or ("$" not in line and "\\" not in line):
        return line or ""

    # Protect existing backtick inline code spans first
    stashed: List[str] = []

    def _stash(m: re.Match) -> str:
        idx = len(stashed)
        stashed.append(m.group(0))
        return f"\x01BT{idx}\x01"

    work = _INLINE_CODE_RE.sub(_stash, line)
    # Normalize `\$n$` or `\$n\$` written by LLM when mixing markdown escapes
    work = re.sub(r"\\\$([^$\n]{1,120}?)\\?\$", r"$\1$", work)

    def _replace_math(m: re.Match) -> str:
        inner = _simplify_latex_tokens(m.group(1))
        if not inner:
            return ""
        # Wrap clean variable/formula expressions in backticks so they render as <code>...</code>
        if "`" not in inner and len(inner) <= 64:
            return f"`{inner}`"
        return inner

    work = re.sub(r"\$\$([^$\n]{1,160}?)\$\$", _replace_math, work)
    work = re.sub(
        r"(?<![\d\\])\$(?!\s)(?!\d+(?:[.,]\d+)?(?:\$|\s+ដល់|\s+ទៅ|\s+USD|\s*$))([^\$\n]{1,140}?)(?<!\s)\$",
        _replace_math,
        work,
    )

    if "\\" in work:
        for cmd, sym in (
            (r"\times", "×"),
            (r"\div", "÷"),
            (r"\leq", "≤"),
            (r"\geq", "≥"),
            (r"\neq", "≠"),
            (r"\cdot", "·"),
        ):
            work = work.replace(cmd, sym)

    return re.sub(r"\x01BT(\d+)\x01", lambda m: stashed[int(m.group(1))], work)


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


def normalize_khmer_nfc(text: str) -> str:
    """Normalizes Unicode text to NFC so Khmer base+coeng+vowel sequences stay canonical."""
    return unicodedata.normalize("NFC", str(text or ""))


_EXPLICIT_ZIP_OR_PROJECT_RE = re.compile(
    r"(?:/project\b|\b(?:zip|project|multi[\s\-]?file|download)\b|ទាញយក|ជា\s*(?:file|ឯកសារ|zip))",
    re.IGNORECASE,
)


def should_package_code_document(
    user_prompt: str = "",
    blocks: Optional[List[Dict[str, Any]]] = None,
    has_previewable_html: bool = False,
) -> bool:
    """
    Returns True ONLY when sending a `.zip` or standalone `.html` file via `sendDocument` is needed:
      1) User explicitly asks for `zip`, `project`, `multi-file`, `/project`, or `ទាញយក`, OR
      2) Response is a previewable HTML web app / Mini App (`has_previewable_html=True`), OR
      3) Multiple genuine programming source files (`>= 2` blocks with distinct source languages/files
         such as `html`+`css`/`js` or multi-module app) that clearly form a multi-file project.
    Single-file Image-to-Code, `/code`, or bug-fix exercises return False -> 1 fast message only.
    """
    prompt_str = (user_prompt or "").strip()
    if _EXPLICIT_ZIP_OR_PROJECT_RE.search(prompt_str):
        return True
    if has_previewable_html:
        return True
    blk_list = blocks or []
    if len(blk_list) >= 2:
        prog_blocks = [
            b for b in blk_list
            if (normalize_language(b.get("lang"), b.get("code", "")) in PROGRAMMING_LANG_SET)
            and normalize_language(b.get("lang"), b.get("code", "")) not in ("text", "bash", "json")
        ]
        # True multi-file web/app projects (e.g. HTML+CSS/JS or >=2 non-trivial files with distinct filenames)
        distinct_files = {str(b.get("filename") or "").strip().lower() for b in prog_blocks if b.get("filename")}
        if len(prog_blocks) >= 2 and (len(distinct_files) >= 2 or any(b.get("is_html") for b in prog_blocks)):
            return True
    return False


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

    text = normalize_khmer_nfc(text)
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


def _format_prose_line_html(line: str, sanitize_latex: bool = False) -> str:
    """Safely converts one Markdown prose line into Telegram-valid HTML."""
    raw = line or ""
    # Strip ugly raw Markdown horizontal rules (`---`, `***`, `___`) completely
    if re.match(r"^\s{0,3}(?:[-*_]\s*){3,}\s*$", raw):
        return ""

    # Normalize Markdown bullet prefix (`- text` / `* text`) cleanly to `• text`
    raw = re.sub(r"^(\s{0,3})[-*]\s+(.+)$", r"\1• \2", raw)

    src_line = clean_prose_inline_latex(raw) if sanitize_latex else raw
    tokens: List[str] = []

    def _stash_code(m: re.Match) -> str:
        idx = len(tokens)
        tokens.append(f"<code>{html.escape(m.group(1), quote=False)}</code>")
        return f"\x00CODE{idx}\x00"

    masked = _INLINE_CODE_RE.sub(_stash_code, src_line)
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
    clean_input = normalize_khmer_nfc(text).strip()
    if not clean_input:
        return []

    effective_max = max(500, min(4050, int(max_chars or DEFAULT_MAX_TELEGRAM_HTML_CHARS)))
    reserve_for_header = 32  # reserve space for optional `(ភាគ X/Y)` header if >1 chunk
    chunk_limit = max(400, effective_max - reserve_for_header)

    segments = split_markdown_segments(clean_input, keep_tg_sdk=keep_tg_sdk)
    if not segments:
        return [html.escape(clean_input, quote=False)[:chunk_limit]]

    has_prog_code = any(
        s.get("type") == "code" and (s.get("lang") or "") in PROGRAMMING_LANG_SET
        for s in segments
    )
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
            prev_blank = False
            # Separate adjacent prose cleanly from code block (collapsing stripped horizontal rules)
            for line_idx, raw_ln in enumerate(prose_lines):
                formatted_ln = _format_prose_line_html(raw_ln, sanitize_latex=has_prog_code)
                is_blank = (formatted_ln == "")
                if is_blank and prev_blank:
                    continue
                prev_blank = is_blank
                prefix = "\n" if cur_parts else ""
                if len(formatted_ln) > chunk_limit - 32:
                    # Oversized prose line -> flush and split cleanly by raw chars
                    for piece in _split_raw_line_for_escaped_budget(raw_ln, chunk_limit - 40):
                        piece_html = _format_prose_line_html(piece, sanitize_latex=has_prog_code)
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


_FENCED_BLOCK_RE = re.compile(r"```([a-zA-Z0-9_+\-\.]*)[ \t]*\r?\n(.*?)```", re.DOTALL)
_BRACE_CHECK_LANGS = frozenset({
    "java", "c", "cpp", "javascript", "typescript", "jsx", "tsx",
    "csharp", "php", "css", "scss", "go", "rust", "kotlin", "swift", "dart",
})


def collapse_to_single_code_block(markdown_text: str, user_prompt: str = "") -> str:
    """
    Guarantees Code-Fix / single-file responses contain strictly ONE fenced code block
    (the complete fixed program), unless user explicitly asked for a multi-file/zip project
    or an HTML/CSS/JS previewable web app.
    """
    text = normalize_khmer_nfc(markdown_text or "").strip()
    if not text or _EXPLICIT_ZIP_OR_PROJECT_RE.search(user_prompt or ""):
        return text

    matches = list(_FENCED_BLOCK_RE.finditer(text))
    if len(matches) <= 1:
        return text

    parsed_blocks: List[Dict[str, Any]] = []
    for idx, m in enumerate(matches):
        raw_lang = (m.group(1) or "").strip()
        body = (m.group(2) or "").strip()
        norm_lang = normalize_language(raw_lang, body)
        is_html_app = (
            norm_lang == "html"
            and ("<!doctype html" in body.lower() or ("<html" in body.lower() and "</html>" in body.lower()))
        )
        is_output_like = (not raw_lang or norm_lang == "text") and len(body.splitlines()) <= 6
        parsed_blocks.append({
            "idx": idx,
            "match": m,
            "lang": norm_lang,
            "body": body,
            "is_prog": (norm_lang in PROGRAMMING_LANG_SET) and not is_output_like,
            "is_html_app": is_html_app,
        })

    # Keep separate HTML/CSS/JS intact when building a web preview app
    if any(b["is_html_app"] for b in parsed_blocks) and any(b["lang"] in ("css", "javascript") for b in parsed_blocks):
        return text

    prog_blocks = [b for b in parsed_blocks if b["is_prog"] and b["body"]]
    if prog_blocks:
        # Fixed code almost always appears last when Gemini emits original snippet + fixed code
        keep_idx = prog_blocks[-1]["idx"]
    else:
        non_empty = [b for b in parsed_blocks if b["body"]]
        keep_idx = non_empty[-1]["idx"] if non_empty else 0

    out_parts: List[str] = []
    cursor = 0
    for b in parsed_blocks:
        m = b["match"]
        out_parts.append(text[cursor:m.start()])
        if b["idx"] == keep_idx:
            out_parts.append(m.group(0))
        else:
            body_lines = [ln.strip() for ln in b["body"].splitlines() if ln.strip()]
            if 1 <= len(body_lines) <= 2 and len(" ".join(body_lines)) <= 120:
                inline_snip = " ".join(body_lines).replace("`", "'")
                out_parts.append(f"`{inline_snip}`")
            else:
                out_parts.append("")
        cursor = m.end()
    out_parts.append(text[cursor:])
    collapsed = re.sub(r"\n{3,}", "\n\n", "".join(out_parts)).strip()
    return collapsed


def validate_code_syntax_safely(code: str, lang: str = "") -> Tuple[bool, str]:
    """
    Safe static validator (NO `exec`/`eval` ever):
    - Python: `ast.parse(code)` catches SyntaxError / IndentationError.
    - JSON: `json.loads(code)`.
    - C/C++/Java/JS/TS/C#/PHP/CSS/Go/Rust/etc.: quote & comment-aware `{}`, `()`, `[]` check.
    """
    src = (code or "").strip()
    if not src:
        return True, ""
    norm = normalize_language(lang, src)

    if norm == "python":
        try:
            ast.parse(src)
            return True, ""
        except SyntaxError as exc:
            line = exc.lineno or 1
            col = exc.offset or 1
            return False, f"Python SyntaxError at line {line}, col {col}: {exc.msg}"
        except Exception as exc:
            return False, f"Python parse error: {exc}"

    if norm == "json":
        try:
            json.loads(src)
            return True, ""
        except Exception as exc:
            return False, f"JSON syntax error: {exc}"

    if norm not in _BRACE_CHECK_LANGS:
        return True, ""

    pairs = {"{": "}", "(": ")", "[": "]"}
    closing_to_open = {"}": "{", ")": "(", "]": "["}
    stack: List[Tuple[str, int]] = []
    n = len(src)
    i = 0
    line = 1
    in_single = False
    in_double = False
    in_backtick = False
    in_line_comment = False
    in_block_comment = False

    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if ch == "\n":
            line += 1
            in_line_comment = False
            i += 1
            continue
        if in_line_comment:
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_single:
            if ch == "\\":
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if in_backtick:
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                in_backtick = False
            i += 1
            continue

        # Comments
        if ch == "/" and nxt == "/":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch == "#" and norm == "php":
            in_line_comment = True
            i += 2
            continue

        # String literals
        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        if ch == "`" and norm in ("javascript", "typescript", "jsx", "tsx"):
            in_backtick = True
            i += 1
            continue

        if ch in pairs:
            stack.append((ch, line))
        elif ch in closing_to_open:
            want_open = closing_to_open[ch]
            if not stack:
                return False, f"Unexpected closing '{ch}' at line {line}"
            top_ch, top_line = stack.pop()
            if top_ch != want_open:
                return False, f"Mismatched '{ch}' at line {line} (expected closing for '{top_ch}' from line {top_line})"
        i += 1

    if in_block_comment:
        return False, "Unclosed /* block comment */"
    if stack:
        top_ch, top_line = stack[-1]
        return False, f"Unclosed '{top_ch}' opened at line {top_line}"
    return True, ""


def validate_markdown_code_safely(markdown_text: str) -> Tuple[bool, str, str, str]:
    """Extracts the primary fenced code block and runs `validate_code_syntax_safely`."""
    text = markdown_text or ""
    matches = list(_FENCED_BLOCK_RE.finditer(text))
    if not matches:
        return True, "", "", ""
    # Validate all substantial programming blocks cleanly
    for m in matches:
        raw_lang = (m.group(1) or "").strip()
        body = (m.group(2) or "").strip()
        norm = normalize_language(raw_lang, body)
        if not body or norm == "text":
            continue
        ok, err = validate_code_syntax_safely(body, norm)
        if not ok:
            return False, norm, body, err
    last = matches[-1]
    body = (last.group(2) or "").strip()
    return True, normalize_language((last.group(1) or "").strip(), body), body, ""
