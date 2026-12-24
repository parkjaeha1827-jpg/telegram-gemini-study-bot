"""
pc_agent/deep_writer.py - Strict Intent Routing, Long-Form Multi-Pass Writer & Grounded Reasoning
==================================================================================================
Fixes three critical `pc_agent/` writing/routing issues cleanly without touching Vercel bot files:
  1. Strict 4-way intent separation:
       - `open_app`: open/focus Word, Excel, PowerPoint, etc. ONLY — NEVER types text!
       - `dictate_exact`: types exact NFC text verbatim — NO title, NO rewrite, NO conclusion!
       - `continue_append`: reads last ~800 chars of active doc and continues seamlessly —
         NO duplicate intro/title and NO conclusion!
       - `generate_deep`: multi-pass deep reasoning writer with anti-hallucination grounding.
  2. Breaks the ~50-sentence single-shot cap & removes mandatory `សេចក្ដីសន្និដ្ឋាន`:
       - Parses explicit length requests (`100 ល្បះ`, `150 ប្រយោគ`, `5 ទំព័រ`, `1500 ពាក្យ`, `វែង`).
       - Multi-pass outline + sequential Part 1/2/... generation (`maxOutputTokens=16384`).
       - Optional conclusion (`off` default | `auto` | `on`): strips forced conclusion headings when `off`!
  3. Deep reasoning & zero-cost evidence grounding:
       - Uses `thinkingBudget=2048` (with `400` fallback in `desktop_agent`) & `temperature=0.25`
         for factual/research topics (`0.65` for creative stories/jokes).
       - Pulls optional evidence from `pc_agent/local_kb.json` and read-only Wikipedia
         (`km.wikipedia.org` fallback `en.wikipedia.org`, timeout `5s`).
       - Enforces `[គួរផ្ទៀងផ្ទាត់៖ ...]` for unverified numbers/dates/citations and runs an
         internal Khmer NFC / mojibake / anti-Thai (`\\u0E00-\\u0E7F`) / dedup self-check pass!
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote

try:
    import desktop_agent as _da
    import human_actions as _ha
except ImportError:
    from pc_agent import desktop_agent as _da  # type: ignore
    from pc_agent import human_actions as _ha  # type: ignore


DEFAULT_LOCAL_KB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "local_kb.json")
_KH_DIGIT_TRANS = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")
_THAI_RE = re.compile(r"[\u0E00-\u0E7F]+")

# Writing / generation verbs that disqualify pure `open_app`
_WRITE_VERBS_RE = re.compile(
    r"(?:សរសេរ|វាយ|បង្កើត(?:អត្ថបទ|ឯកសារ|របាយការណ៍|កិច្ចតែងការ|សំណេរ|រឿង|តារាង|ស្លាយ)|"
    r"តែងសេចក្ដី|និពន្ធ|បកប្រែ|សង្ខេប|អំពី|អត្ថបទ|"
    r"\bwrite\b|\btype\b|\bcompose\b|\bdraft\b|\bgenerate\b|\bcreate\s+(?:a\s+)?(?:doc|report|essay|story|article)\b|\babout\b)",
    re.IGNORECASE,
)

# Pure open/launch app prefixes
_OPEN_APP_RE = re.compile(
    r"^\s*(?:សូម\s*)?(?:ជួយ\s*)?(?:បើក(?:កម្មវិធី)?|ដំណើរការ|ប្ដូរទៅ|open|launch|start|switch\s+to)\s+"
    r"(?:microsoft\s+)?(word|winword|excel|powerpoint|ppt|notepad|chrome|edge|calculator|calc|telegram|កម្មវិធី\s*(?:word|excel|powerpoint))"
    r"(?:\s*(?:ទទេ|ថ្មី|blank|empty|ផង|មួយ|មក|ឱ្យខ្ញុំ|please))*\s*[.។!]*\s*$",
    re.IGNORECASE,
)

# Exact verbatim dictation triggers
_DICTATE_PREFIX_RE = re.compile(
    r"^\s*(?:សូម\s*)?(?:វាយពាក្យថា|វាយតាមនេះ|វាយអត្ថបទថា|វាយថា|សរសេរពាក្យថា|សរសេរថា|វាយ|"
    r"type\s+exactly|dictate|type)\s*[:៖]?\s*([«\"'“”])?(.+?)\1?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_DICTATE_EXPLICIT_RE = re.compile(
    r"^\s*(?:សូម\s*)?(?:វាយពាក្យថា|វាយតាមនេះ|វាយអត្ថបទថា|វាយថា|សរសេរពាក្យថា|សរសេរថា|type\s+exactly|dictate)\s*[:៖]?\s*(.+)$",
    re.IGNORECASE | re.DOTALL,
)

# Continue / append triggers
_CONTINUE_RE = re.compile(
    r"(?:សរសេរបន្ត|បន្តសរសេរ|បន្ថែមទៀត|បន្តល្បះ|សរសេរថែម|កុំទាន់បញ្ចប់|"
    r"\bcontinue\s+writing\b|\bkeep\s+going\b|\badd\s+more\b|\bcontinue\b)",
    re.IGNORECASE,
)

# No-conclusion / explicit-conclusion markers
_NO_CONCLUSION_RE = re.compile(
    r"(?:កុំដាក់(?:សេចក្ដី)?សន្និដ្ឋាន|មិនបាច់(?:ដាក់)?(?:សេចក្ដី)?សន្និដ្ឋាន|"
    r"គ្មាន(?:សេចក្ដី)?សន្និដ្ឋាន|ហាមដាក់(?:សេចក្ដី)?សន្និដ្ឋាន|"
    r"\bno\s+conclusion\b|\bwithout\s+(?:a\s+)?conclusion\b|\bskip\s+conclusion\b)",
    re.IGNORECASE,
)
_YES_CONCLUSION_RE = re.compile(
    r"(?:ដាក់(?:សេចក្ដី)?សន្និដ្ឋាន|មាន(?:សេចក្ដី)?សន្និដ្ឋាន|\binclude\s+conclusion\b|\bwith\s+conclusion\b)",
    re.IGNORECASE,
)

# Creative topics allow higher temperature
_CREATIVE_RE = re.compile(
    r"(?:រឿងកំប្លែង|រឿងខ្លី|ប្រលោមលោក|កំណាព្យ|និទាន|joke|story|poem|fiction|funny)",
    re.IGNORECASE,
)

_CONCLUSION_HEADING_RE = re.compile(
    r"^\s*(?:[១២៣៤៥៦៧៨៩០0-9IVX]+[.\)]\s*)?(?:សេចក្ដីសន្និដ្ឋាន|សន្និដ្ឋាន|conclusion)\s*[:៖]?\s*$",
    re.IGNORECASE,
)


def _nfc(text: Any) -> str:
    return unicodedata.normalize("NFC", str(text or ""))


def _norm_app_key(raw: str) -> str:
    s = str(raw or "").lower().replace("កម្មវិធី", "").strip()
    if s in ("word", "winword"):
        return "word"
    if s in ("excel", "xls", "xlsx"):
        return "excel"
    if s in ("powerpoint", "ppt", "pptx"):
        return "powerpoint"
    if s in ("calculator", "calc"):
        return "calculator"
    return s


# ---------------------------------------------------------------------------
# 1. Strict 4-Way Intent Routing
# ---------------------------------------------------------------------------

def classify_word_or_app_intent(prompt: str, app_sel: str = "auto") -> Dict[str, Any]:
    """
    Strictly separates:
      - `open_app`: open/focus ONLY (NEVER types text or creates essay about Word!)
      - `dictate_exact`: verbatim NFC text (NO title, NO rewrite, NO conclusion!)
      - `continue_append`: seamlessly continue in active document (NO duplicate intro/conclusion!)
      - `generate_deep`: generate new/deep/long-form content!
    """
    clean = _nfc(prompt).strip()
    if not clean:
        return {"intent": "empty", "app": app_sel, "text": ""}

    # 1) Pure `open_app` check (works even when Word/Excel/PowerPoint pill is selected!)
    m_open = _OPEN_APP_RE.match(clean)
    if m_open and not _WRITE_VERBS_RE.search(clean):
        return {
            "intent": "open_app",
            "app": _norm_app_key(m_open.group(1)),
            "text": "",
        }
    # Catch short Khmer phrasing like "បើក Word" / "បើកកម្មវិធី Word ឱ្យខ្ញុំ"
    if len(clean) <= 45 and not _WRITE_VERBS_RE.search(clean):
        m_short = re.search(
            r"(?:បើក(?:កម្មវិធី)?|open|launch|start)\s*(?:microsoft\s+)?(word|excel|powerpoint)\b",
            clean,
            flags=re.IGNORECASE,
        )
        if m_short:
            return {
                "intent": "open_app",
                "app": _norm_app_key(m_short.group(1)),
                "text": "",
            }

    # 2) Explicit verbatim dictation (`វាយពាក្យថា ...` / `សរសេរថា "..."` / `type exactly: ...`)
    m_dict = _DICTATE_EXPLICIT_RE.match(clean)
    if m_dict:
        body = m_dict.group(1).strip()
        # Strip one pair of wrapping quotes if balanced
        for lq, rq in (("«", "»"), ('"', '"'), ("'", "'"), ("“", "”")):
            if len(body) >= 2 and body.startswith(lq) and body.endswith(rq):
                body = body[1:-1].strip()
                break
        if body:
            return {
                "intent": "dictate_exact",
                "app": app_sel,
                "text": _nfc(body),
            }

    # 3) Continue / append inside active document
    if _CONTINUE_RE.search(clean) and not re.search(r"បង្កើត(?:ឯកសារ)?ថ្មី|new\s+document", clean, re.IGNORECASE):
        return {
            "intent": "continue_append",
            "app": app_sel,
            "text": clean,
        }

    # 4) Default: deep writing / generation
    return {
        "intent": "generate_deep",
        "app": app_sel,
        "text": clean,
    }


# ---------------------------------------------------------------------------
# 2. Length Parser, Sentence Counter & Optional Conclusion Control
# ---------------------------------------------------------------------------

def parse_requested_length(prompt: str) -> Dict[str, Any]:
    """
    Parses explicit Khmer/English length requests:
      - `100 ល្បះ` / `១៥០ ប្រយោគ` -> `target_sentences`
      - `1500 ពាក្យ` / `1000 words` -> `target_words`
      - `5 ទំព័រ` / `3 pages` -> `target_pages`
      - `វែង` / `លម្អិត` / `long` / `detailed` -> `target_sentences >= 60`
    """
    clean = _nfc(prompt).translate(_KH_DIGIT_TRANS)
    target_sentences = 0
    target_words = 0
    target_pages = 0

    m_s = re.search(r"(\d{1,4})\s*(?:ល្បះ|ប្រយោគ|sentences?)", clean, re.IGNORECASE)
    if m_s:
        target_sentences = max(1, min(400, int(m_s.group(1))))

    m_w = re.search(r"(\d{2,5})\s*(?:ពាក្យ|words?)", clean, re.IGNORECASE)
    if m_w:
        target_words = max(20, min(15000, int(m_w.group(1))))

    m_p = re.search(r"(\d{1,2})\s*(?:ទំព័រ|pages?)", clean, re.IGNORECASE)
    if m_p:
        target_pages = max(1, min(20, int(m_p.group(1))))
        if target_sentences == 0:
            target_sentences = target_pages * 30

    if target_sentences == 0 and target_words == 0 and re.search(r"(?:សរសេរវែង|លម្អិត|ក្បោះក្បាយ|long\s+form|detailed|in-depth)", clean, re.IGNORECASE):
        target_sentences = 60

    is_long_form = (target_sentences > 40) or (target_words > 700) or (target_pages >= 2)
    return {
        "target_sentences": target_sentences,
        "target_words": target_words,
        "target_pages": target_pages,
        "is_long_form": is_long_form,
    }


def count_sentences(text: str) -> int:
    """Counts Khmer/English sentences split on `។`, `៕`, `.`, `?`, `!` (ignoring decimals like `3.14`)."""
    s = _nfc(text).strip()
    if not s:
        return 0
    # Mask decimal numbers (`3.14` -> `3_14`) before splitting
    masked = re.sub(r"(\d)\.(\d)", r"\1_\2", s)
    parts = [p.strip() for p in re.split(r"[។៕.?!]+", masked) if p.strip()]
    return len(parts)


def resolve_include_conclusion(prompt: str, toggle_mode: str = "off") -> str:
    """
    Resolves `'off' | 'auto' | 'on'`.
    Explicit user prohibition (`កុំដាក់សន្និដ្ឋាន` / `no conclusion`) ALWAYS wins -> `'off'`!
    Default toggle is `'off'` (NO forced conclusion!).
    """
    clean = _nfc(prompt)
    if _NO_CONCLUSION_RE.search(clean):
        return "off"
    if _YES_CONCLUSION_RE.search(clean):
        return "on"
    tm = str(toggle_mode or "off").strip().lower()
    if tm in ("on", "true", "1", "yes"):
        return "on"
    if tm == "auto":
        return "auto"
    return "off"


def strip_forced_conclusion_text(text: str) -> str:
    """Deterministically strips any trailing `សេចក្ដីសន្និដ្ឋាន` / `សន្និដ្ឋាន` section when forbidden."""
    lines = _nfc(text).splitlines()
    out: List[str] = []
    skipping = False
    for line in lines:
        s = line.strip()
        if _CONCLUSION_HEADING_RE.match(s):
            skipping = True
            continue
        if re.match(r"^(?:សេចក្ដីសន្និដ្ឋាន|សន្និដ្ឋាន)\s*[:៖]", s):
            skipping = True
            continue
        if not skipping:
            out.append(line)
    return "\n".join(out).strip()


# ---------------------------------------------------------------------------
# 3. Khmer / Mojibake / Anti-Thai / Dedup Self-Check
# ---------------------------------------------------------------------------

def sanitize_generated_khmer(text: str, allow_thai: bool = False) -> str:
    """
    Internal self-check pass before typing into Word:
      - Repairs UTF-8-as-Latin-1 mojibake
      - Enforces Unicode NFC
      - Strips stray Thai characters (`\\u0E00-\\u0E7F`)
      - Removes exact duplicate consecutive non-empty lines
    """
    raw_lines = str(text or "").splitlines()
    fixed_lines: List[str] = []
    for ln in raw_lines:
        try:
            if _ha.detect_utf8_latin1_mojibake(ln):
                ln = ln.encode("latin-1").decode("utf-8")
        except Exception:
            pass
        fixed_lines.append(ln)
    s = _nfc("\n".join(fixed_lines))
    if not allow_thai:
        s = _THAI_RE.sub("", s)
    lines = s.splitlines()
    deduped: List[str] = []
    prev_norm = ""
    for line in lines:
        cur = re.sub(r"[ \t]+", " ", line).strip()
        if not cur:
            if deduped and deduped[-1] != "":
                deduped.append("")
            continue
        if cur == prev_norm:
            continue
        deduped.append(cur)
        prev_norm = cur
    return "\n".join(deduped).strip()


# ---------------------------------------------------------------------------
# 4. Zero-Cost Evidence Grounding (local_kb.json + km/en Wikipedia)
# ---------------------------------------------------------------------------

def _load_local_kb_notes(topic: str, kb_path: Optional[str] = None) -> List[Dict[str, str]]:
    path = kb_path or DEFAULT_LOCAL_KB_PATH
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return []
    entries = data if isinstance(data, list) else (data.get("notes") or data.get("entries") or [])
    topic_low = _nfc(topic).lower()
    low_tokens = [t for t in re.split(r"[\s,.;:។?!]+", topic_low) if len(t) >= 2]
    hits: List[Dict[str, str]] = []
    for ent in entries:
        if not isinstance(ent, dict):
            continue
        title = _nfc(ent.get("title") or "")
        body = _nfc(ent.get("content") or ent.get("text") or "")
        title_low = title.lower().strip()
        blob = f"{title} {body}".lower()
        title_hit = bool(title_low and len(title_low) >= 2 and title_low in topic_low)
        token_hit = any(t in blob for t in low_tokens)
        if not low_tokens or title_hit or token_hit:
            hits.append({"source": f"local_kb:{title or 'note'}", "text": body[:900]})
        if len(hits) >= 3:
            break
    return hits


def _fetch_wikipedia_summary(topic: str, timeout_sec: float = 5.0) -> Optional[Dict[str, str]]:
    """Read-only zero-key Wikipedia lookup (`km.wikipedia.org` fallback `en.wikipedia.org`)."""
    clean_topic = re.sub(
        r"(?:សូម)?(?:សរសេរ|វាយ|បង្កើត|តែង)(?:\s*\d+\s*(?:ល្បះ|ប្រយោគ|ពាក្យ|ទំព័រ))?\s*(?:អំពី|ស្ដីពី|about)?",
        "",
        _nfc(topic),
        flags=re.IGNORECASE,
    ).strip(" «»\"'។:")
    if not clean_topic or len(clean_topic) < 2:
        return None
    try:
        import requests
    except Exception:
        return None
    for lang in ("km", "en"):
        try:
            url = f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{quote(clean_topic)}"
            r = requests.get(url, headers={"User-Agent": "DARA-LocalAgent/1.0"}, timeout=timeout_sec)
            if r.status_code == 200:
                payload = json.loads((r.content or b"{}").decode("utf-8", errors="replace"))
                extract = _nfc(payload.get("extract") or "").strip()
                if extract and len(extract) >= 40:
                    return {
                        "source": f"{lang}.wikipedia.org",
                        "title": _nfc(payload.get("title") or clean_topic),
                        "text": extract[:1400],
                    }
        except Exception:
            continue
    return None


def gather_evidence_grounding(
    topic: str,
    kb_path: Optional[str] = None,
    wiki_fetcher: Optional[Callable[[str], Optional[Dict[str, str]]]] = None,
    enable_web: bool = True,
) -> Dict[str, Any]:
    """Collects verified factual context from local KB + read-only Wikipedia."""
    sources: List[Dict[str, str]] = []
    chunks: List[str] = []

    for note in _load_local_kb_notes(topic, kb_path=kb_path):
        sources.append({"label": note["source"], "title": note["source"]})
        chunks.append(f"[{note['source']}]\n{note['text']}")

    if enable_web:
        wf = wiki_fetcher or _fetch_wikipedia_summary
        try:
            wiki_res = wf(topic)
            if isinstance(wiki_res, dict) and wiki_res.get("text"):
                lbl = str(wiki_res.get("source") or "wikipedia.org")
                ttl = str(wiki_res.get("title") or topic)
                sources.append({"label": lbl, "title": ttl})
                chunks.append(f"[{lbl} — {ttl}]\n{wiki_res['text']}")
        except Exception:
            pass

    return {
        "context_text": "\n\n".join(chunks),
        "sources": sources,
    }


# ---------------------------------------------------------------------------
# 5. Deep Multi-Pass Generator (`generate_deep_document_parts`)
# ---------------------------------------------------------------------------

_DEEP_SYSTEM_PROMPT = (
    "You are DARA DEEP KHMER WRITER & RESEARCH ANALYST.\n"
    "Write rich, accurate, logically structured Cambodian Khmer (Unicode NFC), unless the user asks in English.\n"
    "STRICT ANTI-HALLUCINATION RULES:\n"
    "- NEVER invent statistics, exact dates, law articles, author names, quotes, URLs, or historical facts without verified evidence.\n"
    "- When a specific detail cannot be verified, write `[គួរផ្ទៀងផ្ទាត់៖ ...]` instead of guessing!\n"
    "- NEVER output Thai characters (\\u0E00-\\u0E7F)!\n"
    "- Write natural flowing sentences with proper Khmer punctuation `។`.\n"
    "- Return STRICT JSON ONLY: {\"heading\": \"...\", \"paragraphs\": [\"...\"]}"
)


def _call_deep_json(
    caller: Any,
    system_instruction: str,
    user_parts: List[Dict[str, Any]],
    max_output_tokens: int,
    temperature: float,
    thinking_budget: int,
    timeout_sec: Tuple[float, float],
    api_key: Optional[str] = None,
) -> Tuple[bool, Dict[str, Any], str]:
    try:
        res = caller(
            system_instruction=system_instruction,
            user_parts=user_parts,
            api_key=api_key,
            max_output_tokens=max_output_tokens,
            temperature=temperature,
            timeout_sec=timeout_sec,
            thinking_budget=thinking_budget,
        )
    except TypeError:
        res = caller(
            system_instruction=system_instruction,
            user_parts=user_parts,
            api_key=api_key,
            max_output_tokens=max_output_tokens,
            temperature=temperature,
        )
    if isinstance(res, tuple) and len(res) >= 3:
        return bool(res[0]), (res[1] if isinstance(res[1], dict) else {}), str(res[2] or "")
    return False, {}, "invalid_caller"


def generate_deep_document_parts(
    prompt: str,
    quality_mode: str = "deep",
    include_conclusion: str = "off",
    existing_tail_text: str = "",
    is_continue: bool = False,
    attachments: Optional[Sequence[Any]] = None,
    kb_path: Optional[str] = None,
    wiki_fetcher: Optional[Callable[[str], Optional[Dict[str, str]]]] = None,
    gemini_caller: Any = None,
    progress_fn: Optional[Callable[[str], None]] = None,
    stop_event: Any = None,
    api_key: Optional[str] = None,
    max_parts: int = 8,
) -> Dict[str, Any]:
    """
    Generates single-pass OR multi-pass long-form Khmer/English prose hitting explicit
    length targets (`80/100/200` sentences!) with grounded evidence and strict conclusion control.
    """
    clean_prompt = _nfc(prompt).strip()
    len_req = parse_requested_length(clean_prompt)
    eff_conc = "off" if is_continue else resolve_include_conclusion(clean_prompt, toggle_mode=include_conclusion)
    is_creative = bool(_CREATIVE_RE.search(clean_prompt))
    is_deep = (str(quality_mode or "deep").lower() != "fast")

    # Thinking budget & temperature tuned by task type
    tb = 2048 if is_deep else 0
    temp = 0.65 if is_creative else 0.25
    max_toks = 16384 if is_deep else 8192

    grounding = gather_evidence_grounding(
        clean_prompt,
        kb_path=kb_path,
        wiki_fetcher=wiki_fetcher,
        enable_web=(not is_creative),
    )

    caller = gemini_caller or _da._call_gemini_rest_json
    target_sent = len_req["target_sentences"] or (0 if len_req["target_words"] else 25)
    # Decide number of sequential parts (roughly ~35 sentences/part for reliable depth without truncation)
    if target_sent > 40:
        planned_parts = min(max_parts, max(2, (target_sent + 34) // 35))
    elif len_req["target_words"] > 700:
        planned_parts = min(max_parts, max(2, (len_req["target_words"] + 549) // 550))
    else:
        planned_parts = 1

    # Optional inline attachments (PDF/image) attached on Part 1
    att_parts: List[Dict[str, Any]] = []
    if attachments:
        try:
            try:
                import attachment_loader as _aload
            except ImportError:
                from pc_agent import attachment_loader as _aload  # type: ignore
            att_parts, _as = _aload.build_gemini_inline_parts(attachments, prompt=clean_prompt)
        except Exception:
            att_parts = []

    sections_out: List[Dict[str, Any]] = []
    total_sentences = 0
    total_words = 0
    rolling_tail = _nfc(existing_tail_text)[-800:] if existing_tail_text else ""

    for p_idx in range(1, planned_parts + 1):
        if stop_event is not None and bool(stop_event.is_set()):
            raise _ha.TaskAbortedError("Stopped by user")

        remaining_sent = max(1, target_sent - total_sentences) if target_sent else 25
        per_part_sent = (
            min(45, remaining_sent)
            if p_idx < planned_parts
            else max(10, remaining_sent)
        )
        if progress_fn is not None:
            try:
                progress_fn(f"⏳ កំពុងសរសេរភាគ {p_idx}/{planned_parts} (~{total_sentences}/{target_sent or '?'} ល្បះ)...")
            except Exception:
                pass

        conc_rule = (
            "FORBIDDEN: Do NOT include ANY conclusion, 'សេចក្ដីសន្និដ្ឋាន', or 'សន្និដ្ឋាន' heading or paragraph!"
            if (eff_conc == "off" or p_idx < planned_parts)
            else "You MAY end this final part with a concise conclusion if appropriate."
        )
        cont_block = (
            f"\n[Previous Text Tail — continue smoothly WITHOUT repeating title/intro!]\n{rolling_tail}\n"
            if rolling_tail
            else ""
        )
        ground_block = (
            f"\n[Verified Evidence Sources — use facts accurately, do NOT fabricate!]\n{grounding['context_text']}\n"
            if grounding["context_text"]
            else ""
        )
        part_prompt = (
            f"[Request]\n{clean_prompt}\n"
            f"[Part {p_idx}/{planned_parts}]\n"
            f"Write approximately {per_part_sent} rich, distinct sentences in Khmer (using `។`).\n"
            f"Do NOT repeat previous points or sentences.\n"
            f"{conc_rule}"
            f"{ground_block}{cont_block}"
        )
        u_parts = (list(att_parts) if p_idx == 1 else []) + [{"text": part_prompt}]
        ok_p, parsed_p, err_p = _call_deep_json(
            caller,
            system_instruction=_DEEP_SYSTEM_PROMPT,
            user_parts=u_parts,
            max_output_tokens=max_toks,
            temperature=temp,
            thinking_budget=tb,
            timeout_sec=(6.0, 55.0) if is_deep else (4.0, 28.0),
            api_key=api_key,
        )
        if not ok_p or not isinstance(parsed_p, dict):
            if sections_out:
                break
            return {
                "ok": False,
                "reply_kh": f"⚠️ មិនអាចសរសេរអត្ថបទបានទេ៖ {err_p[:140]}",
                "sections": [],
                "sources": grounding["sources"],
                "error": err_p,
            }

        heading = sanitize_generated_khmer(str(parsed_p.get("heading") or "").strip())
        if eff_conc == "off" and _CONCLUSION_HEADING_RE.match(heading):
            heading = ""
        raw_paras = parsed_p.get("paragraphs") or []
        if isinstance(raw_paras, str):
            raw_paras = [raw_paras]
        clean_paras: List[str] = []
        for rp in raw_paras:
            cp = sanitize_generated_khmer(str(rp or ""))
            if eff_conc == "off":
                cp = strip_forced_conclusion_text(cp)
            if cp:
                clean_paras.append(cp)

        if not clean_paras:
            continue
        sections_out.append({"heading": heading, "paragraphs": clean_paras})
        joined_part = "\n".join(clean_paras)
        total_sentences += count_sentences(joined_part)
        total_words += len(joined_part.split())
        rolling_tail = (rolling_tail + "\n" + joined_part)[-800:]

    # Safety top-up loop: if user requested explicit sentence count (e.g. 100) and still short, run 1-2 extra pass(es)
    extra_guard = 0
    while target_sent > 0 and total_sentences < int(target_sent * 0.92) and extra_guard < 3 and sections_out:
        if stop_event is not None and bool(stop_event.is_set()):
            raise _ha.TaskAbortedError("Stopped by user")
        extra_guard += 1
        need = target_sent - total_sentences
        if progress_fn is not None:
            try:
                progress_fn(f"⏳ កំពុងសរសេរបំពេញបន្ថែម (~{total_sentences}/{target_sent} ល្បះ)...")
            except Exception:
                pass
        u_parts = [{
            "text": (
                f"[Request]\n{clean_prompt}\n"
                f"Currently written: {total_sentences} sentences. Need {need} MORE distinct sentences to reach {target_sent}.\n"
                f"{'FORBIDDEN: Do NOT add ANY conclusion/សេចក្ដីសន្និដ្ឋាន!' if eff_conc == 'off' else ''}\n"
                f"[Previous Tail]\n{rolling_tail}"
            )
        }]
        ok_e, parsed_e, _err_e = _call_deep_json(
            caller,
            system_instruction=_DEEP_SYSTEM_PROMPT,
            user_parts=u_parts,
            max_output_tokens=max_toks,
            temperature=temp,
            thinking_budget=tb,
            timeout_sec=(6.0, 55.0),
            api_key=api_key,
        )
        if not ok_e or not isinstance(parsed_e, dict):
            break
        raw_ep = parsed_e.get("paragraphs") or []
        if isinstance(raw_ep, str):
            raw_ep = [raw_ep]
        ep_clean = []
        for rp in raw_ep:
            cp = sanitize_generated_khmer(str(rp or ""))
            if eff_conc == "off":
                cp = strip_forced_conclusion_text(cp)
            if cp:
                ep_clean.append(cp)
        if not ep_clean:
            break
        sections_out.append({"heading": "", "paragraphs": ep_clean})
        joined_e = "\n".join(ep_clean)
        total_sentences += count_sentences(joined_e)
        total_words += len(joined_e.split())
        rolling_tail = (rolling_tail + "\n" + joined_e)[-800:]

    src_labels = ", ".join(s["label"] for s in grounding["sources"][:3])
    summary = f"✅ បានសរសេរចប់ (~{total_sentences} ល្បះ · {len(sections_out)} ភាគ)"
    if src_labels:
        summary += f" | ប្រភព៖ {src_labels}"
    if eff_conc == "off":
        summary += " (គ្មានសន្និដ្ឋាន)"

    return {
        "ok": bool(sections_out),
        "sections": sections_out,
        "sentences": total_sentences,
        "words": total_words,
        "include_conclusion": eff_conc,
        "sources": grounding["sources"],
        "thinking_budget_used": tb,
        "temperature_used": temp,
        "reply_kh": summary,
        "error": "",
    }
