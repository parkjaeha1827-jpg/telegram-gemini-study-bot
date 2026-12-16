"""
torn_paper_reconstructor.py - Torn Paper / Document Reconstructor for Vercel Telegram Bot

Lightweight serverless module (uses only `Pillow` + existing `GEMINI_API_KEY` REST API):
1. User Flow:
   - Mode 1 (Instant 1-Photo): Photo with caption `ផ្គុំក្រដាស` / `/restore` / `/stitch` (or reply `/restore` to photo).
   - Mode 2 (Multi-Photo / Album): `/restore` or `/stitch` or `/start` menu button `🧩 ផ្គុំក្រដាសរហែក`
     enters collection mode (1-10 pieces persisted in Upstash Redis + `/tmp` + RAM), with inline buttons
     `🧩 ផ្គុំក្រដាសឥឡូវនេះ` (`restore:run`) and `❌ បោះបង់` (`restore:cancel`).
2. Stage 1 (Forensic Vision Analysis):
   - Downloads pieces to `/tmp`, EXIF-orients & resizes via Pillow to max 1600px.
   - Sends all pieces to Gemini Vision (`gemini-2.5-pro` primary, fallback `gemini-2.5-flash`, `gemini-2.5-flash-lite`).
   - Detects piece order, rotation angles, edge alignment, full Khmer+English reading order,
     contextual fill-ins wrapped in `[...]`, and Confidence Score (0-100%).
3. Stage 2 (Dual Output Images):
   - Image #1 (Photorealistic Stitched Paper): `gemini-2.5-flash-image` -> `imagen-3.0-generate-002`,
     with crash-free Pillow rotation/crop/stitch fallback if image generation API is unavailable.
   - Image #2 (Clean Reconstructed A4 Document Sheet `.png`): Pillow crisp white A4 sheet with
     Khmer/English font support, border, header `ឯកសារដែលបានផ្គុំឡើងវិញ`, and `[...]` highlighted spans.
4. Delivers both images + full reconstructed text summary to Telegram and cleans up ALL `/tmp` files in `finally:`.
"""

import os
import io
import re
import json
import time
import uuid
import html
import base64
import tempfile
from typing import Any, Dict, List, Optional, Tuple

import requests

try:
    from http_client import http_post as _SHARED_HTTP_POST, upstash_pipeline as _UPSTASH_PIPELINE
except Exception:
    _SHARED_HTTP_POST = None  # type: ignore
    _UPSTASH_PIPELINE = None  # type: ignore

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
MAX_RESTORE_PIECES = 10
MAX_PIECE_DIM_PX = 1400
PIECE_JPEG_QUALITY = 88
GEMINI_25_THINKING_BUDGET = 2048
SESSION_TTL_SECONDS = 30 * 60

# Working Gemini Vision model chain synced with `voice_reader_service.py` & `gemini_solver.py`
# (`thinkingConfig` with `thinkingBudget=2048` ONLY on `gemini-2.5-flash`; NEVER on non-2.5 models)
VISION_RECONSTRUCT_MODELS: List[Tuple[str, float]] = [
    ("gemini-2.5-flash", 28.0),
    ("gemini-flash-latest", 16.0),
    ("gemini-3.1-flash-lite", 14.0),
    ("gemini-flash-lite-latest", 14.0),
    ("gemini-2.0-flash", 14.0),
]

IMAGE_EDIT_TIMEOUT_SECONDS = 12.0
IMAGE_EDIT_MODELS: List[str] = [
    "gemini-2.5-flash-image",
]

IMAGEN_FALLBACK_MODELS: List[str] = [
    "imagen-3.0-generate-002",
]

_RESTORE_TRIGGER_RE = re.compile(
    r"(?:^|\s)(?:/restore(?:@\w+)?|/stitch(?:@\w+)?)(?=$|\s)"
    r"|(?:ផ្គុំក្រដាសរហែក|ផ្គុំក្រដាស|ស្ដារក្រដាស|ស្តារក្រដាស|តក្រដាស|ផ្គុំឯកសារ)"
    r"|\b(?:restore\s+paper|stitch\s+paper|torn\s+paper|reconstruct\s+paper)\b",
    re.IGNORECASE,
)

FORENSIC_SYSTEM_PROMPT = """You are an elite Forensic Document Jigsaw Puzzle Solver specializing in Khmer and English torn/shredded paper reconstruction.

CRITICAL RULE:
The torn paper fragments in the photograph(s) are SCRAMBLED, OUT OF ORDER, ROTATED, OR UPSIDE-DOWN!
NEVER read the fragments in the photo's visual top-to-bottom or left-to-right order! You MUST physically solve the jigsaw puzzle first.

Solve strictly in 3 reasoning stages inside the JSON output:
STAGE 1 (`fragments`):
- Detect EVERY individual torn paper fragment visible across the photo(s) and assign sequential IDs `F1`, `F2`, `F3`, ...
- For each fragment record:
  * `id`: "F1", "F2", ...
  * `photo_index`: 1-based photo number where it appears
  * `location`: its position inside the photo (e.g. "top-left", "center", "bottom-right")
  * `rotation_needed`: clockwise rotation degrees (`0`, `90`, `180`, `270`, or exact angle) required to orient its writing upright
  * `grid_row`, `grid_col`: target 0-based row and column AFTER solving the puzzle
  * `text_after_rotation`: exact text & partial/cut-off letter strokes readable AFTER rotating it upright
  * `edges`: describe each side (e.g. "top=straight original margin, right=jagged tear cutting across red ink/ruled lines")

STAGE 2 (`stitching_logic`):
- Match complementary jagged tear contours, split characters (both English letters and Khmer consonants/vowels/subscripts ជើងអក្សរ/ស្រៈ), notebook ruled/grid lines, ink color, and grammatical/semantic flow.
- List explicit fragment joins in Khmer/English, e.g. `F3 (180°) + F1 (0°) -> តភ្ជាប់ពាក្យ "moon"`, `F4 នៅជួរលើ F2`.

STAGE 3 (`reconstructed_text` & `confidence`):
- Output the complete reassembled text in its TRUE original document reading order (top-to-bottom, left-to-right).
- Preserve exact Khmer Unicode (never mix Thai script into Khmer) and English spelling.
- Put `[...]` ONLY around words/characters that are genuinely missing due to a missing fragment (never bracket text that was recovered by stitching two fragments together).
- Set `confidence` (integer 0-100).

Return ONLY valid JSON (no markdown fences):
{
  "document_title": "Short title or ឯកសារដែលបានផ្គុំឡើងវិញ",
  "fragments": [
    {
      "id": "F1",
      "photo_index": 1,
      "location": "top-left",
      "rotation_needed": 180,
      "grid_row": 0,
      "grid_col": 1,
      "text_after_rotation": "...oon light",
      "edges": "left=torn edge cutting letter, top=straight margin"
    }
  ],
  "stitching_logic": [
    "F3 (0°) + F1 (180°) -> តភ្ជាប់គែមរហែក និងពាក្យ 'moon'",
    "F4 នៅជួរលើ F2 តាមបន្ទាត់ក្រឡាសៀវភៅ"
  ],
  "reconstructed_text": "Full properly ordered text with \\n paragraphs and [...] only for truly missing parts",
  "confidence": 92,
  "visual_description": "Concise English description of paper color, ruled lines, ink colors, and handwriting/print style"
}"""

# In-memory warm cache + `/tmp` fallback + Upstash Redis for Vercel stateless persistence
_RAM_SESSIONS: Dict[str, Dict[str, Any]] = {}


def _get_tmp_dir() -> str:
    if os.name != "nt" and os.path.isdir("/tmp"):
        return "/tmp"
    return tempfile.gettempdir()


def _tmp_path(filename: str) -> str:
    return os.path.join(_get_tmp_dir(), filename)


def _safe_remove(path: Optional[str]) -> None:
    if not path:
        return
    try:
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass


def _post_json(url: str, headers: Dict[str, str], payload: Dict[str, Any], timeout: float) -> Any:
    if _SHARED_HTTP_POST is not None:
        return _SHARED_HTTP_POST(url, headers=headers, json=payload, timeout=timeout)
    return requests.post(url, headers=headers, json=payload, timeout=timeout)


def _get_kv_creds() -> Tuple[str, str]:
    kv_url = (os.environ.get("KV_REST_API_URL") or os.environ.get("UPSTASH_REDIS_REST_URL") or "").strip()
    kv_tok = (os.environ.get("KV_REST_API_TOKEN") or os.environ.get("UPSTASH_REDIS_REST_TOKEN") or "").strip()
    return kv_url, kv_tok


def _sessions_file_path() -> str:
    return _tmp_path("torn_paper_restore_sessions.json")


def _load_tmp_sessions() -> Dict[str, Any]:
    path = _sessions_file_path()
    try:
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
                if isinstance(data, dict):
                    return data
    except Exception:
        pass
    return {}


def _save_tmp_sessions(data: Dict[str, Any]) -> None:
    path = _sessions_file_path()
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
    except Exception:
        pass


def get_restore_session(chat_id: int) -> Optional[Dict[str, Any]]:
    """Loads active torn-paper collection session for `chat_id` (Upstash KV -> RAM -> `/tmp`)."""
    cid_str = str(chat_id)
    now = time.time()

    kv_url, kv_tok = _get_kv_creds()
    if kv_url and kv_tok and _UPSTASH_PIPELINE is not None:
        try:
            res = _UPSTASH_PIPELINE(kv_url, kv_tok, [["GET", f"torn_restore:{cid_str}"]], timeout=2.0)
            if res and res[0]:
                parsed = json.loads(res[0]) if isinstance(res[0], str) else res[0]
                if isinstance(parsed, dict) and parsed.get("active"):
                    if now - float(parsed.get("updated_at") or 0) <= SESSION_TTL_SECONDS:
                        _RAM_SESSIONS[cid_str] = parsed
                        return parsed
        except Exception:
            pass

    sess = _RAM_SESSIONS.get(cid_str)
    if not sess:
        disk = _load_tmp_sessions()
        sess = disk.get(cid_str)
        if isinstance(sess, dict):
            _RAM_SESSIONS[cid_str] = sess

    if isinstance(sess, dict) and sess.get("active"):
        if now - float(sess.get("updated_at") or 0) <= SESSION_TTL_SECONDS:
            return sess
        clear_restore_session(chat_id)
    return None


def save_restore_session(chat_id: int, session: Dict[str, Any]) -> None:
    cid_str = str(chat_id)
    session["updated_at"] = time.time()
    _RAM_SESSIONS[cid_str] = session

    disk = _load_tmp_sessions()
    disk[cid_str] = session
    _save_tmp_sessions(disk)

    kv_url, kv_tok = _get_kv_creds()
    if kv_url and kv_tok and _UPSTASH_PIPELINE is not None:
        try:
            payload_str = json.dumps(session, ensure_ascii=False)
            _UPSTASH_PIPELINE(
                kv_url,
                kv_tok,
                [["SET", f"torn_restore:{cid_str}", payload_str, "EX", str(SESSION_TTL_SECONDS)]],
                timeout=2.0,
            )
        except Exception:
            pass


def clear_restore_session(chat_id: int) -> None:
    cid_str = str(chat_id)
    _RAM_SESSIONS.pop(cid_str, None)
    disk = _load_tmp_sessions()
    if cid_str in disk:
        disk.pop(cid_str, None)
        _save_tmp_sessions(disk)

    kv_url, kv_tok = _get_kv_creds()
    if kv_url and kv_tok and _UPSTASH_PIPELINE is not None:
        try:
            _UPSTASH_PIPELINE(kv_url, kv_tok, [["DEL", f"torn_restore:{cid_str}"]], timeout=2.0)
        except Exception:
            pass


def start_restore_session(chat_id: int) -> Dict[str, Any]:
    sess = {
        "active": True,
        "file_ids": [],
        "updated_at": time.time(),
    }
    save_restore_session(chat_id, sess)
    return sess


def add_piece_to_session(chat_id: int, file_id: str) -> Tuple[int, bool]:
    """
    Appends `file_id` into active session for `chat_id` (max 10 pieces).
    Returns `(current_count, limit_reached)`.
    """
    sess = get_restore_session(chat_id) or start_restore_session(chat_id)
    fids: List[str] = list(sess.get("file_ids") or [])
    if file_id and file_id not in fids:
        if len(fids) >= MAX_RESTORE_PIECES:
            return len(fids), True
        fids.append(file_id)
    sess["file_ids"] = fids
    sess["active"] = True
    save_restore_session(chat_id, sess)
    return len(fids), len(fids) >= MAX_RESTORE_PIECES


def is_restore_session_active(chat_id: int) -> bool:
    return get_restore_session(chat_id) is not None


def is_restore_request(caption_or_text: str) -> bool:
    """Returns True if caption/text explicitly triggers torn-paper reconstruction."""
    txt = (caption_or_text or "").strip()
    if not txt:
        return False
    return bool(_RESTORE_TRIGGER_RE.search(txt))


def build_restore_keyboard() -> Dict[str, Any]:
    return {
        "inline_keyboard": [
            [{"text": "🧩 ផ្គុំក្រដាសឥឡូវនេះ", "callback_data": "restore:run"}],
            [{"text": "❌ បោះបង់", "callback_data": "restore:cancel"}],
        ]
    }


def _collect_gemini_keys(solver: Optional[Any] = None) -> List[str]:
    keys: List[str] = []
    seen = set()

    def _add(k: str) -> None:
        clean = (k or "").strip().strip('"').strip("'")
        if clean and clean not in seen:
            seen.add(clean)
            keys.append(clean)

    if solver is not None:
        ordered_fn = getattr(solver, "_ordered_api_keys", None)
        if callable(ordered_fn):
            try:
                for k in ordered_fn() or []:
                    _add(str(k))
            except Exception:
                pass
        for k in getattr(solver, "api_keys", None) or []:
            _add(str(k))
        if getattr(solver, "api_key", None):
            _add(str(solver.api_key))

    try:
        from gemini_solver import get_gemini_api_keys, filter_healthy_keys
        for k in get_gemini_api_keys() or []:
            _add(k)
        return filter_healthy_keys(keys)
    except Exception:
        pass

    for env_name in ("GEMINI_API_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = (os.environ.get(env_name) or "").strip()
        if val:
            for part in re.split(r"[,\s]+", val):
                _add(part)
    return keys


def _mark_key_cooldown(api_key: str) -> None:
    try:
        from gemini_solver import mark_key_cooldown
        mark_key_cooldown(api_key)
    except Exception:
        pass


def preprocess_piece_to_tmp(raw_bytes: bytes, idx: int, max_dim: int = MAX_PIECE_DIM_PX) -> Tuple[str, bytes]:
    """
    Saves & prepares a torn paper photo into `/tmp/torn_piece_<uuid>_<idx>.jpg` via Pillow:
    - EXIF auto-orient & RGB conversion
    - Resizes to max 1400px preserving aspect ratio (`JPEG`, `quality=88`)
    - Applies gentle contrast + sharpness boost on dim/low-contrast photos so torn edges,
      notebook ruled lines, and faint red pen / pencil handwriting stand out clearly.
    Returns `(tmp_file_path, processed_jpeg_bytes)`.
    """
    from PIL import Image, ImageOps, ImageEnhance, ImageStat

    im = Image.open(io.BytesIO(raw_bytes))
    im = ImageOps.exif_transpose(im)
    if im.mode != "RGB":
        im = im.convert("RGB")

    w, h = im.size
    if max(w, h) > max_dim:
        scale = max_dim / float(max(w, h))
        new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
        im = im.resize(new_size, resample)

    # Gentle adaptive contrast & sharpness enhancement for dim/hazy photos (faint pencil / red ink / tear lines)
    try:
        gray_stat = ImageStat.Stat(im.convert("L"))
        luma_std = float(gray_stat.stddev[0]) if gray_stat.stddev else 60.0
        if luma_std < 48.0:
            contrast_factor = 1.25 if luma_std < 34.0 else 1.16
            im = ImageEnhance.Contrast(im).enhance(contrast_factor)
            im = ImageEnhance.Sharpness(im).enhance(1.14)
        else:
            im = ImageEnhance.Sharpness(im).enhance(1.06)
    except Exception:
        pass

    out_path = _tmp_path(f"torn_piece_{uuid.uuid4().hex[:10]}_{idx}.jpg")
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=PIECE_JPEG_QUALITY, optimize=True)
    jpeg_bytes = buf.getvalue()
    with open(out_path, "wb") as fh:
        fh.write(jpeg_bytes)
    return out_path, jpeg_bytes


def _parse_forensic_json(raw_text: str, piece_count: int) -> Dict[str, Any]:
    """Robustly extracts 3-stage jigsaw JSON (`fragments`, `stitching_logic`, `reconstructed_text`, `confidence`)."""
    txt = (raw_text or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt)

    parsed: Optional[Dict[str, Any]] = None
    try:
        obj = json.loads(txt)
        if isinstance(obj, dict):
            parsed = obj
    except Exception:
        m = re.search(r"\{[\s\S]*\}", txt)
        if m:
            try:
                obj = json.loads(m.group(0))
                if isinstance(obj, dict):
                    parsed = obj
            except Exception:
                parsed = None

    if not parsed:
        return {
            "document_title": "ឯកសារដែលបានផ្គុំឡើងវិញ",
            "confidence": 75,
            "confidence_score": 75,
            "fragments": [],
            "stitching_logic": [],
            "pieces": [{"index": i + 1, "rotation_deg": 0, "grid_row": 0, "grid_col": i, "edge_match": ""} for i in range(piece_count)],
            "reconstructed_text": txt or "មិនអាចស្រង់អត្ថបទបានច្បាស់លាស់ទេ។",
            "forensic_notes": "បានវិភាគ និងផ្គុំអត្ថបទពីបំណែកក្រដាសដោយស្វ័យប្រវត្តិ។",
            "visual_description": "Clean straightened sheet of white paper with original ink text and all tears seamlessly repaired.",
        }

    # Confidence (supports both `confidence` and legacy `confidence_score`)
    raw_conf = parsed.get("confidence") if parsed.get("confidence") is not None else parsed.get("confidence_score", 80)
    try:
        conf = int(float(str(raw_conf).replace("%", "").strip()))
    except Exception:
        conf = 80
    conf = max(0, min(100, conf))

    title = str(parsed.get("document_title") or "ឯកសារដែលបានផ្គុំឡើងវិញ").strip()
    title = re.sub(r"[\u0E00-\u0E7F]+", "", title).strip() or "ឯកសារដែលបានផ្គុំឡើងវិញ"
    body = str(parsed.get("reconstructed_text") or "").strip()
    body = re.sub(r"[\u0E00-\u0E7F]+", "", body).strip()
    vis_desc = str(parsed.get("visual_description") or "").strip()

    # Normalize `fragments` (Stage 1) and synthesize `pieces` for Pillow stitcher compatibility
    raw_frags = parsed.get("fragments") if isinstance(parsed.get("fragments"), list) else []
    fragments: List[Dict[str, Any]] = []
    pieces_compat: List[Dict[str, Any]] = []
    for idx, f in enumerate(raw_frags, start=1):
        if not isinstance(f, dict):
            continue
        fid = str(f.get("id") or f"F{idx}").strip()
        try:
            rot = int(float(f.get("rotation_needed") if f.get("rotation_needed") is not None else f.get("rotation_deg", 0)))
        except Exception:
            rot = 0
        try:
            p_idx = int(f.get("photo_index") or idx)
        except Exception:
            p_idx = idx
        try:
            g_row = int(f.get("grid_row") or 0)
        except Exception:
            g_row = 0
        try:
            g_col = int(f.get("grid_col") if f.get("grid_col") is not None else (idx - 1))
        except Exception:
            g_col = idx - 1
        frag_clean = {
            "id": fid,
            "photo_index": p_idx,
            "location": str(f.get("location") or "").strip(),
            "rotation_needed": rot,
            "grid_row": g_row,
            "grid_col": g_col,
            "text_after_rotation": re.sub(r"[\u0E00-\u0E7F]+", "", str(f.get("text_after_rotation") or "")).strip(),
            "edges": str(f.get("edges") or "").strip(),
        }
        fragments.append(frag_clean)
        pieces_compat.append({
            "index": p_idx,
            "rotation_deg": rot,
            "grid_row": g_row,
            "grid_col": g_col,
            "edge_match": f"{fid} ({frag_clean['location']})",
        })

    if not pieces_compat and isinstance(parsed.get("pieces"), list):
        pieces_compat = parsed["pieces"]

    # Normalize `stitching_logic` (Stage 2) as clean list of strings
    raw_logic = parsed.get("stitching_logic")
    stitching_logic: List[str] = []
    if isinstance(raw_logic, list):
        for step in raw_logic:
            s = re.sub(r"[\u0E00-\u0E7F]+", "", str(step or "")).strip()
            if s:
                stitching_logic.append(s)
    elif isinstance(raw_logic, str) and raw_logic.strip():
        for line in raw_logic.replace("\r\n", "\n").split("\n"):
            s = re.sub(r"[\u0E00-\u0E7F]+", "", line).strip(" -•*")
            if s:
                stitching_logic.append(s)

    notes = str(parsed.get("forensic_notes") or "").strip()
    notes = re.sub(r"[\u0E00-\u0E7F]+", "", notes).strip()
    if not notes and stitching_logic:
        notes = "; ".join(stitching_logic[:3])

    return {
        "document_title": title,
        "confidence": conf,
        "confidence_score": conf,
        "fragments": fragments,
        "stitching_logic": stitching_logic,
        "pieces": pieces_compat,
        "reconstructed_text": body or "រកមិនឃើញអត្ថបទច្បាស់លាស់នៅលើបំណែកក្រដាសនេះទេ។",
        "forensic_notes": notes,
        "visual_description": vis_desc or "Flat straightened white paper document with original ink text and zero tear lines.",
    }


def analyze_and_reconstruct_text(
    piece_jpegs: List[bytes],
    api_keys: List[str],
    user_hint: str = "",
) -> Tuple[bool, Dict[str, Any], str]:
    """
    Stage 1 (Scrambled Jigsaw Puzzle Vision Solver):
    - `gemini-2.5-flash` with controlled `thinkingBudget: 2048`, `temperature: 0.1`,
      `maxOutputTokens: 4096`, Timeout `28s` so it solves unordered/rotated/upside-down fragments accurately.
    - Fallbacks (`gemini-flash-latest`, `gemini-3.1-flash-lite`, `gemini-flash-lite-latest`, `gemini-2.0-flash`)
      strictly WITHOUT `thinkingConfig`.
    Returns `(ok, parsed_result_dict, model_used_or_aggregated_errors)`.
    """
    if not api_keys:
        return False, {}, "មិនទាន់បានកំណត់ GEMINI_API_KEY ទេ។"
    if not piece_jpegs:
        return False, {}, "គ្មានរូបភាពបំណែកក្រដាសសម្រាប់វិភាគទេ។"

    parts: List[Dict[str, Any]] = []
    for idx, jpg in enumerate(piece_jpegs, start=1):
        parts.append({"text": f"--- Photo #{idx} (contains scrambled/rotated torn paper fragment(s)) ---"})
        parts.append({
            "inline_data": {
                "mime_type": "image/jpeg",
                "data": base64.b64encode(jpg).decode("ascii"),
            }
        })

    hint_line = f"\nUser note: {user_hint.strip()}\n" if (user_hint or "").strip() else ""
    parts.append({
        "text": (
            f"IMPORTANT: The torn paper fragments across the {len(piece_jpegs)} photograph(s) above are "
            "SCRAMBLED, OUT OF ORDER, ROTATED, OR UPSIDE-DOWN. Do NOT read them in the photo's top-to-bottom order!"
            f"{hint_line}\n"
            "Step 1: List every fragment (F1, F2, ...) with its photo location, clockwise rotation_needed to make text upright, "
            "text_after_rotation, and edges.\n"
            "Step 2: Explain stitching_logic by matching jagged tear edges, split English/Khmer letters (ស្រៈ/ជើងអក្សរ), "
            "notebook lines, and grammar (e.g. 'F3 + F1 -> ...').\n"
            "Step 3: Output the properly reordered reconstructed_text (use [...] ONLY for truly missing parts) and confidence (0-100).\n"
            "Return ONLY the JSON object."
        )
    })

    base_payload: Dict[str, Any] = {
        "system_instruction": {"parts": [{"text": FORENSIC_SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": 4096,
            "responseMimeType": "application/json",
        },
        "safetySettings": [
            {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_ONLY_HIGH"},
            {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_ONLY_HIGH"},
            {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_ONLY_HIGH"},
            {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_ONLY_HIGH"},
        ],
    }

    errors: List[str] = []
    for model_name, req_timeout in VISION_RECONSTRUCT_MODELS:
        model_payload = dict(base_payload)
        gen_cfg = dict(base_payload["generationConfig"])
        # STRICT: Only attach controlled `thinkingConfig` (`thinkingBudget: 2048`) to `gemini-2.5-*` models
        if model_name.startswith("gemini-2.5-"):
            gen_cfg["thinkingConfig"] = {"thinkingBudget": GEMINI_25_THINKING_BUDGET}
        model_payload["generationConfig"] = gen_cfg

        model_err = ""
        for key in api_keys:
            url = f"{GEMINI_API_BASE}/models/{model_name}:generateContent?key={key}"
            headers = {
                "Content-Type": "application/json; charset=utf-8",
                "x-goog-api-key": key,
            }
            payload = dict(model_payload)
            try:
                resp = _post_json(url, headers=headers, payload=payload, timeout=req_timeout)
                # Strip thinkingConfig or responseMimeType if rejected with HTTP 400
                if resp.status_code == 400 and (
                    "thinkingConfig" in payload.get("generationConfig", {})
                    or "responseMimeType" in (resp.text or "")
                ):
                    p2 = dict(payload)
                    gc = dict(payload["generationConfig"])
                    gc.pop("thinkingConfig", None)
                    if "responsemimetype" in (resp.text or "").lower():
                        gc.pop("responseMimeType", None)
                    p2["generationConfig"] = gc
                    resp = _post_json(url, headers=headers, payload=p2, timeout=req_timeout)

                if resp.status_code == 200:
                    resp.encoding = "utf-8"
                    cands = (resp.json() or {}).get("candidates") or []
                    if cands:
                        out_parts = (cands[0].get("content") or {}).get("parts") or []
                        text_out = "".join(
                            p.get("text", "")
                            for p in out_parts
                            if isinstance(p, dict) and p.get("text") and not p.get("thought")
                        ).strip()
                        if text_out:
                            parsed = _parse_forensic_json(text_out, len(piece_jpegs))
                            return True, parsed, model_name
                    model_err = "empty response"
                    break

                if resp.status_code in (429, 503):
                    _mark_key_cooldown(key)
                    model_err = f"HTTP {resp.status_code}"
                    continue
                if resp.status_code in (401, 403):
                    model_err = f"HTTP {resp.status_code}"
                    continue
                if resp.status_code == 404:
                    model_err = "404"
                    break
                short_body = " ".join((resp.text or "").split())[:50]
                model_err = f"HTTP {resp.status_code}" + (f" ({short_body})" if resp.status_code == 400 and short_body else "")
                break
            except requests.exceptions.Timeout:
                model_err = f"Timeout ({int(req_timeout)}s)"
                print(f"[TornPaper Vision] {model_name} timed out ({req_timeout}s) -> switching to fallback")
                break
            except Exception as e:
                model_err = type(e).__name__
                print(f"[TornPaper Vision] {model_name} error: {e}")
                break

        if model_err:
            errors.append(f"{model_name}: {model_err}")

    return False, {}, (" | ".join(errors) if errors else "Gemini Vision unavailable")


def stitch_pieces_with_pillow(
    piece_jpegs: List[bytes],
    pieces_meta: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[str, bytes]:
    """
    Crash-free Pillow fallback stitcher: rotates each torn piece according to Gemini's
    estimated `rotation_deg`, trims outer margins, arranges pieces by `(grid_row, grid_col)`
    onto a clean warm paper sheet, and writes `/tmp/torn_stitched_<uuid>.png`.
    """
    from PIL import Image, ImageOps, ImageDraw

    meta_by_idx: Dict[int, Dict[str, Any]] = {}
    for item in pieces_meta or []:
        if isinstance(item, dict):
            try:
                meta_by_idx[int(item.get("index") or 0)] = item
            except Exception:
                pass

    processed_imgs: List[Tuple[int, int, Any]] = []
    for idx, jpg in enumerate(piece_jpegs, start=1):
        im = Image.open(io.BytesIO(jpg))
        im = ImageOps.exif_transpose(im).convert("RGB")
        meta = meta_by_idx.get(idx) or {}
        rot = 0.0
        try:
            rot = float(meta.get("rotation_deg") or 0)
        except Exception:
            rot = 0.0
        if abs(rot) > 2.0:
            # Pillow rotate is counter-clockwise; negate clockwise angle
            im = im.rotate(-rot, expand=True, fillcolor=(248, 246, 240))
        row = int(meta.get("grid_row") or 0) if str(meta.get("grid_row", "")).lstrip("-").isdigit() else 0
        col = int(meta.get("grid_col") or (idx - 1)) if str(meta.get("grid_col", "")).lstrip("-").isdigit() else (idx - 1)
        processed_imgs.append((row, col, im))

    # Group into rows; if all share row 0 and > 3 pieces, fold into balanced 2-col grid
    rows_map: Dict[int, List[Tuple[int, Any]]] = {}
    for r, c, im in processed_imgs:
        rows_map.setdefault(r, []).append((c, im))

    if len(rows_map) == 1 and len(processed_imgs) > 2:
        # Balanced 2-column grid for readability
        rows_list: List[List[Any]] = []
        only_row = [im for _, im in sorted(list(rows_map.values())[0], key=lambda p: p[0])]
        for i in range(0, len(only_row), 2):
            rows_list.append(only_row[i : i + 2])
    else:
        rows_list = [
            [im for _, im in sorted(cols, key=lambda p: p[0])]
            for _, cols in sorted(rows_map.items(), key=lambda kv: kv[0])
        ]

    # Normalize each tile so composite canvas fits neatly around ~1200px wide
    pad = 24
    gap = 10
    target_canvas_w = 1200
    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)

    scaled_rows: List[List[Any]] = []
    row_heights: List[int] = []
    for row_imgs in rows_list:
        cols_n = max(1, len(row_imgs))
        avail_w = target_canvas_w - (2 * pad) - (gap * (cols_n - 1))
        tile_max_w = max(240, avail_w // cols_n)
        norm_row = []
        max_h = 0
        for im in row_imgs:
            w, h = im.size
            scale = min(1.0, tile_max_w / float(max(1, w)))
            nw = max(1, int(round(w * scale)))
            nh = max(1, int(round(h * scale)))
            if nw != w or nh != h:
                im = im.resize((nw, nh), resample)
            norm_row.append(im)
            max_h = max(max_h, nh)
        scaled_rows.append(norm_row)
        row_heights.append(max_h)

    total_h = (2 * pad) + sum(row_heights) + gap * max(0, len(row_heights) - 1)
    canvas = Image.new("RGB", (target_canvas_w, max(400, total_h)), (248, 246, 240))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([10, 10, target_canvas_w - 11, canvas.size[1] - 11], outline=(203, 213, 225), width=2)

    cur_y = pad
    for row_imgs, rh in zip(scaled_rows, row_heights):
        row_w = sum(im.size[0] for im in row_imgs) + gap * max(0, len(row_imgs) - 1)
        cur_x = max(pad, (target_canvas_w - row_w) // 2)
        for im in row_imgs:
            y_off = cur_y + max(0, (rh - im.size[1]) // 2)
            canvas.paste(im, (cur_x, y_off))
            draw.rectangle(
                [cur_x, y_off, cur_x + im.size[0] - 1, y_off + im.size[1] - 1],
                outline=(148, 163, 184),
                width=1,
            )
            cur_x += im.size[0] + gap
        cur_y += rh + gap

    out_path = _tmp_path(f"torn_stitched_{uuid.uuid4().hex[:10]}.png")
    buf = io.BytesIO()
    canvas.save(buf, format="PNG", optimize=True)
    png_bytes = buf.getvalue()
    with open(out_path, "wb") as fh:
        fh.write(png_bytes)
    return out_path, png_bytes


def generate_photorealistic_stitched_image(
    piece_jpegs: List[bytes],
    analysis: Dict[str, Any],
    api_keys: List[str],
) -> Tuple[str, bytes, str]:
    """
    Stage 2 — Image #1 (Photorealistic Stitched Paper Image):
    1. Primary: `gemini-2.5-flash-image` (`generateContent` with `responseModalities: ["TEXT", "IMAGE"]`),
       sending ALL torn paper fragments + forensic alignment instruction to stitch into one flat intact sheet.
    2. Secondary: `imagen-3.0-generate-002` (`:predict`) using visual description.
    3. Guaranteed Crash-Free Fallback: `stitch_pieces_with_pillow()` (rotates & stitches pieces neatly).
    Returns `(tmp_file_path, png_or_jpeg_bytes, engine_label)`.
    """
    doc_title = str(analysis.get("document_title") or "Document")
    vis_desc = str(analysis.get("visual_description") or "Flat straightened white paper document.")
    recon_excerpt = str(analysis.get("reconstructed_text") or "")[:1200]
    stitching_steps = analysis.get("stitching_logic") or []
    stitch_map_txt = "\n".join(f"- {s}" for s in stitching_steps[:8]) if isinstance(stitching_steps, list) else str(stitching_steps)
    frag_lines: List[str] = []
    for f in (analysis.get("fragments") or [])[:10]:
        if isinstance(f, dict):
            frag_lines.append(
                f"{f.get('id', '?')} (loc={f.get('location', '?')}, rotate={f.get('rotation_needed', 0)}deg, "
                f"target=row{f.get('grid_row', 0)}/col{f.get('grid_col', 0)})"
            )
    frag_map_txt = "; ".join(frag_lines)

    edit_prompt = (
        "Photorealistically MOVE, ROTATE, and STITCH ALL of these scrambled torn paper fragments into ONE complete, flat, "
        "straightened rectangular sheet of paper photographed cleanly from directly above (top-down scan view). "
        "DO NOT keep the fragments in their scrambled/scattered input positions! Reorder and rotate every fragment according "
        "to the exact Jigsaw Stitching Map below so all torn edges and split characters align seamlessly.\n"
        "Completely remove every tear line, jagged gap, fold, shadow, and background table surface while preserving "
        "the exact original handwriting or printed text, Khmer and English characters, ink color, ruled lines, stamps, "
        "signatures, and paper texture.\n"
        f"Paper appearance: {vis_desc}\n"
        + (f"Fragment rotations & target positions: {frag_map_txt}\n" if frag_map_txt else "")
        + (f"Jigsaw Stitching Map:\n{stitch_map_txt}\n" if stitch_map_txt else "")
        + f"Correctly ordered reconstructed text (MUST appear in this exact order): {recon_excerpt}"
    )

    if api_keys:
        img_deadline = time.monotonic() + IMAGE_EDIT_TIMEOUT_SECONDS
        # 1. Try Gemini Native Multimodal Image Editing (`gemini-2.5-flash-image`, hard cap 12s)
        req_parts: List[Dict[str, Any]] = []
        for jpg in piece_jpegs[:6]:
            req_parts.append({
                "inline_data": {
                    "mime_type": "image/jpeg",
                    "data": base64.b64encode(jpg).decode("ascii"),
                }
            })
        req_parts.append({"text": edit_prompt})

        for model_name in IMAGE_EDIT_MODELS:
            remaining = img_deadline - time.monotonic()
            if remaining < 2.0:
                break
            for key in api_keys[:1]:
                url = f"{GEMINI_API_BASE}/models/{model_name}:generateContent?key={key}"
                headers = {"Content-Type": "application/json", "x-goog-api-key": key}
                payload = {
                    "contents": [{"role": "user", "parts": req_parts}],
                    "generationConfig": {
                        "responseModalities": ["TEXT", "IMAGE"],
                    },
                }
                try:
                    resp = _post_json(
                        url,
                        headers=headers,
                        payload=payload,
                        timeout=min(IMAGE_EDIT_TIMEOUT_SECONDS, max(2.0, remaining)),
                    )
                    if resp.status_code == 200:
                        cands = (resp.json() or {}).get("candidates") or []
                        for cand in cands:
                            for part in (cand.get("content") or {}).get("parts") or []:
                                inline = part.get("inlineData") or part.get("inline_data")
                                if inline and inline.get("data"):
                                    raw_img = base64.b64decode(inline["data"])
                                    if raw_img and len(raw_img) > 4096:
                                        out_path = _tmp_path(f"torn_ai_{uuid.uuid4().hex[:10]}.png")
                                        with open(out_path, "wb") as fh:
                                            fh.write(raw_img)
                                        return out_path, raw_img, model_name
                    elif resp.status_code in (429, 503):
                        _mark_key_cooldown(key)
                        break
                    elif resp.status_code == 404:
                        break
                except Exception as e:
                    print(f"[TornPaper ImageEdit] {model_name} skipped (fallback to Pillow): {e}")
                    break

        # 2. Try Imagen 3 ONLY if significant time budget remains inside the 12s cap
        remaining = img_deadline - time.monotonic()
        if remaining >= 4.0:
            imagen_prompt = (
                f"Top-down flat scanned photograph of a restored intact paper document titled '{doc_title}'. "
                f"{vis_desc} All torn edges seamlessly healed, clean flat lighting, sharp readable document look."
            )
            for im_model in IMAGEN_FALLBACK_MODELS:
                for key in api_keys[:1]:
                    url = f"{GEMINI_API_BASE}/models/{im_model}:predict?key={key}"
                    headers = {"Content-Type": "application/json", "x-goog-api-key": key}
                    payload = {
                        "instances": [{"prompt": imagen_prompt}],
                        "parameters": {"sampleCount": 1, "aspectRatio": "3:4"},
                    }
                    try:
                        resp = _post_json(
                            url,
                            headers=headers,
                            payload=payload,
                            timeout=min(IMAGE_EDIT_TIMEOUT_SECONDS, remaining),
                        )
                        if resp.status_code == 200:
                            preds = (resp.json() or {}).get("predictions") or []
                            if preds and isinstance(preds[0], dict):
                                b64_img = preds[0].get("bytesBase64Encoded")
                                if b64_img:
                                    raw_img = base64.b64decode(b64_img)
                                    if raw_img and len(raw_img) > 4096:
                                        out_path = _tmp_path(f"torn_imagen_{uuid.uuid4().hex[:10]}.png")
                                        with open(out_path, "wb") as fh:
                                            fh.write(raw_img)
                                        return out_path, raw_img, im_model
                    except Exception as e:
                        print(f"[TornPaper Imagen] {im_model} skipped (fallback to Pillow): {e}")

    # 3. Guaranteed Crash-Free Pillow Stitch Fallback (always returns cleanly within <0.5s)
    out_path, png_bytes = stitch_pieces_with_pillow(piece_jpegs, analysis.get("pieces"))
    return out_path, png_bytes, "Pillow Auto-Stitch"


def _ensure_khmer_font_path(bold: bool = False) -> Optional[str]:
    """
    Finds a Khmer+Latin TrueType font on Windows/Linux, or caches a lightweight
    NotoSansKhmer TTF into `/tmp` on Vercel Linux so Khmer never renders as boxes.
    """
    candidates = [
        _tmp_path("NotoSansKhmer-Bold.ttf" if bold else "NotoSansKhmer-Regular.ttf"),
        _tmp_path("NotoSansKhmer-Variable.ttf"),
        "/usr/share/fonts/truetype/noto/NotoSansKhmer-Bold.ttf" if bold else "/usr/share/fonts/truetype/noto/NotoSansKhmer-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansKhmer-Regular.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansKhmer-Regular.ttf",
        "C:\\Windows\\Fonts\\LeelaUIb.ttf" if bold else "C:\\Windows\\Fonts\\LeelawUI.ttf",
        "C:\\Windows\\Fonts\\KhmerUIb.ttf" if bold else "C:\\Windows\\Fonts\\KhmerUI.ttf",
        "C:\\Windows\\Fonts\\DaunPenh.ttf",
        "C:\\Windows\\Fonts\\arialbd.ttf" if bold else "C:\\Windows\\Fonts\\arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for p in candidates:
        if p and os.path.isfile(p) and os.path.getsize(p) > 8192:
            return p

    # On Vercel Linux without preinstalled Khmer TTF, download NotoSansKhmer (~140KB) into /tmp once
    if os.name != "nt":
        target = _tmp_path("NotoSansKhmer-Variable.ttf")
        font_urls = [
            "https://raw.githubusercontent.com/google/fonts/main/ofl/notosanskhmer/NotoSansKhmer%5Bwdth%2Cwght%5D.ttf",
            "https://cdn.jsdelivr.net/gh/google/fonts@main/ofl/notosanskhmer/NotoSansKhmer%5Bwdth%2Cwght%5D.ttf",
        ]
        for furl in font_urls:
            try:
                r = requests.get(furl, timeout=6.0)
                if r.status_code == 200 and len(r.content) > 20000:
                    with open(target, "wb") as fh:
                        fh.write(r.content)
                    return target
            except Exception:
                continue
    return None


def _load_font(size: int, bold: bool = False) -> Any:
    from PIL import ImageFont

    font_path = _ensure_khmer_font_path(bold=bold)
    if font_path:
        try:
            return ImageFont.truetype(font_path, size=size)
        except Exception:
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _wrap_text_to_width(draw: Any, text: str, font: Any, max_width: int) -> List[str]:
    """Wraps Khmer + English paragraphs accurately by measured pixel width."""
    wrapped_lines: List[str] = []
    for raw_para in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        para = raw_para.strip()
        if not para:
            wrapped_lines.append("")
            continue

        # Split keeping bracketed tokens [...] intact when possible
        tokens = re.findall(r"\[[^\]]+\]|\S+|\s+", para)
        cur_line = ""
        for tok in tokens:
            candidate = cur_line + tok
            if draw.textlength(candidate, font=font) <= max_width:
                cur_line = candidate
            else:
                if cur_line.strip():
                    wrapped_lines.append(cur_line.rstrip())
                    cur_line = ""
                tok_clean = tok.lstrip()
                if not tok_clean:
                    continue
                if draw.textlength(tok_clean, font=font) <= max_width:
                    cur_line = tok_clean
                else:
                    # Break very long unspaced Khmer strings cleanly by grapheme/character width
                    piece = ""
                    for ch in tok_clean:
                        if piece and draw.textlength(piece + ch, font=font) > max_width:
                            wrapped_lines.append(piece)
                            piece = ch
                        else:
                            piece += ch
                    cur_line = piece
        if cur_line.strip():
            wrapped_lines.append(cur_line.rstrip())
    return wrapped_lines


def render_clean_document_sheet_png(
    analysis: Dict[str, Any],
    piece_count: int = 1,
) -> Tuple[str, bytes]:
    """
    Stage 2 — Image #2 (Clean Reconstructed A4 Document Sheet `.png`):
    Generates a crisp white A4 sheet (1240 x >=1754 px) with professional double border,
    header `ឯកសារដែលបានផ្គុំឡើងវិញ`, Confidence Score badge, clean Khmer/English typography,
    and subtle blue highlighting on `[...]` contextually reconstructed words.
    """
    from PIL import Image, ImageDraw

    width = 1240
    min_height = 1754  # Standard A4 ratio @ ~150 DPI
    margin_x = 92
    max_text_w = width - (2 * margin_x)

    font_header = _load_font(40, bold=True)
    font_sub = _load_font(22, bold=False)
    font_title = _load_font(30, bold=True)
    font_body = _load_font(27, bold=False)
    font_footer = _load_font(20, bold=False)

    # Dummy draw for layout measurement
    tmp_im = Image.new("RGB", (width, 200), (255, 255, 255))
    tmp_draw = ImageDraw.Draw(tmp_im)

    doc_title = str(analysis.get("document_title") or "ឯកសារដែលបានផ្គុំឡើងវិញ").strip()
    body_text = str(analysis.get("reconstructed_text") or "").strip()
    conf = int(analysis.get("confidence_score", 80))

    title_lines = _wrap_text_to_width(tmp_draw, doc_title, font_title, max_text_w) if doc_title and doc_title != "ឯកសារដែលបានផ្គុំឡើងវិញ" else []
    body_lines = _wrap_text_to_width(tmp_draw, body_text, font_body, max_text_w)

    line_h_title = 44
    line_h_body = 44
    header_block_h = 205
    title_block_h = (len(title_lines) * line_h_title + 26) if title_lines else 0
    body_block_h = max(1, len(body_lines)) * line_h_body + 60
    footer_block_h = 115

    total_h = max(min_height, header_block_h + title_block_h + body_block_h + footer_block_h)
    total_h = min(total_h, 4200)  # Keep Telegram photo aspect ratio crisp & safe

    img = Image.new("RGB", (width, total_h), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    # Outer frame & clean paper borders
    draw.rectangle([24, 24, width - 25, total_h - 25], outline=(203, 213, 225), width=2)
    draw.rectangle([34, 34, width - 35, total_h - 35], outline=(226, 232, 240), width=1)
    # Royal Navy top accent bar
    draw.rectangle([34, 34, width - 35, 50], fill=(30, 58, 138))

    # Header banner
    y = 76
    header_txt = "ឯកសារដែលបានផ្គុំឡើងវិញ"
    draw.text((margin_x, y), header_txt, font=font_header, fill=(15, 23, 42))
    y += 58

    meta_txt = f"Reconstructed Document  •  ភាពច្បាស់លាស់: {conf}%  •  បំណែកសរុប: {piece_count}"
    draw.text((margin_x, y), meta_txt, font=font_sub, fill=(71, 85, 105))
    y += 42
    draw.line([(margin_x, y), (width - margin_x, y)], fill=(30, 58, 138), width=2)
    y += 28

    # Optional document title
    if title_lines:
        for tline in title_lines:
            draw.text((margin_x, y), tline, font=font_title, fill=(30, 41, 59))
            y += line_h_title
        y += 12
        draw.line([(margin_x, y), (width - margin_x, y)], fill=(226, 232, 240), width=1)
        y += 18

    # Body text with `[...]` inferred spans rendered in distinct royal blue
    bracket_split_re = re.compile(r"(\[[^\]]+\])")
    max_body_y = total_h - footer_block_h
    for line in body_lines:
        if y + line_h_body > max_body_y:
            draw.text((margin_x, y), "... (មានអត្ថបទបន្តនៅក្នុងសារអក្សរពេញលេញ)", font=font_sub, fill=(100, 116, 139))
            break
        if not line:
            y += int(line_h_body * 0.65)
            continue
        cur_x = float(margin_x)
        for seg in bracket_split_re.split(line):
            if not seg:
                continue
            is_inferred = seg.startswith("[") and seg.endswith("]")
            color = (29, 78, 216) if is_inferred else (15, 23, 42)
            draw.text((cur_x, y), seg, font=font_body, fill=color)
            cur_x += float(draw.textlength(seg, font=font_body))
        y += line_h_body

    # Footer legend
    fy = total_h - 86
    draw.line([(margin_x, fy), (width - margin_x, fy)], fill=(203, 213, 225), width=1)
    fy += 18
    draw.text(
        (margin_x, fy),
        "[...] = ពាក្យ/តួអក្សរដែលស្មានបំពេញតាមបរិបទ  •  Telegram Study Bot Forensic Restorer",
        font=font_footer,
        fill=(100, 116, 139),
    )

    out_path = _tmp_path(f"torn_sheet_{uuid.uuid4().hex[:10]}.png")
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    png_bytes = buf.getvalue()
    with open(out_path, "wb") as fh:
        fh.write(png_bytes)
    return out_path, png_bytes


def run_torn_paper_reconstruction(
    bot: Any,
    chat_id: int,
    message_id: Any,
    file_ids: List[str],
    user_hint: str = "",
) -> bool:
    """
    End-to-end 2-stage torn paper reconstruction & Telegram delivery:
    - Downloads all photos -> Pillow max 1600px in `/tmp`
    - Stage 1: Gemini Vision (`gemini-2.5-pro` -> `gemini-2.5-flash`) forensic analysis
    - Stage 2: Image #1 (Photorealistic stitched paper) + Image #2 (Clean A4 document `.png`)
    - Sends both images + full reconstructed text summary to Telegram
    - Cleans up EVERY `/tmp` file in `finally:`.
    """
    if not file_ids:
        bot.send_message(
            chat_id,
            "⚠️ មិនទាន់មានរូបភាពបំណែកក្រដាសទេ! សូមផ្ញើរូបបំណែកក្រដាសយ៉ាងតិច ១ សន្លឹកសិន។",
            reply_to_message_id=message_id,
        )
        return True

    piece_count = min(len(file_ids), MAX_RESTORE_PIECES)
    bot.send_chat_action(chat_id, "upload_photo")
    bot.send_message(
        chat_id,
        f"🧩 <b>កំពុងវិភាគ និងផ្គុំបំណែកក្រដាសចំនួន {piece_count} សន្លឹក...</b>\n"
        "⏳ <i>កំពុងតម្រង់ទិស ផ្គូផ្គងគែមអក្សរ និងបង្កើតរូបភាពឯកសារស្អាតជូនអ្នក (ប្រហែល ៣–៨ វិនាទី)</i>",
        reply_to_message_id=message_id,
        parse_mode="HTML",
    )

    tmp_paths: List[str] = []
    try:
        piece_jpegs: List[bytes] = []
        for idx, fid in enumerate(file_ids[:MAX_RESTORE_PIECES], start=1):
            raw_bytes = bot.get_file_bytes(fid)
            if not raw_bytes:
                continue
            try:
                p_path, p_jpg = preprocess_piece_to_tmp(raw_bytes, idx=idx, max_dim=MAX_PIECE_DIM_PX)
                tmp_paths.append(p_path)
                piece_jpegs.append(p_jpg)
            except Exception as e:
                print(f"[TornPaper Preprocess Warning] piece #{idx}: {e}")

        if not piece_jpegs:
            bot.send_message(
                chat_id,
                "❌ មិនអាចទាញយក ឬបើករូបភាពបំណែកក្រដាសបានទេ សូមព្យាយាមផ្ញើរូបភាពច្បាស់ម្ដងទៀត។",
                reply_to_message_id=message_id,
            )
            return True

        api_keys = _collect_gemini_keys(getattr(bot, "solver", None))
        bot.send_chat_action(chat_id, "typing")

        # Stage 1: Forensic Vision Text & Layout Reconstruction
        ok_vis, analysis, vision_model = analyze_and_reconstruct_text(
            piece_jpegs,
            api_keys=api_keys,
            user_hint=user_hint,
        )
        if not ok_vis:
            bot.send_message(
                chat_id,
                f"⚠️ <b>មិនអាចវិភាគបំណែកក្រដាសបាននៅពេលនេះទេ</b> ({html.escape(vision_model)})\n"
                "សូមព្យាយាមផ្ញើរូបភាពដែលមានពន្លឺច្បាស់ម្ដងទៀតនៅបន្តិចទៀត។",
                reply_to_message_id=message_id,
                parse_mode="HTML",
            )
            return True

        # Stage 2: Generate BOTH Reconstructed Images (graceful fallback -> NEVER crash or abandon result)
        bot.send_chat_action(chat_id, "upload_photo")
        try:
            stitched_path, stitched_bytes, stitch_engine = generate_photorealistic_stitched_image(
                piece_jpegs,
                analysis=analysis,
                api_keys=api_keys,
            )
        except Exception as e:
            print(f"[TornPaper Stage2 Fallback] {e}")
            stitched_path, stitched_bytes = stitch_pieces_with_pillow(piece_jpegs, analysis.get("pieces"))
            stitch_engine = "Pillow Auto-Stitch"
        tmp_paths.append(stitched_path)

        sheet_path, sheet_bytes = render_clean_document_sheet_png(
            analysis=analysis,
            piece_count=len(piece_jpegs),
        )
        tmp_paths.append(sheet_path)

        conf = int(analysis.get("confidence", analysis.get("confidence_score", 80)))
        doc_title = str(analysis.get("document_title") or "ឯកសារដែលបានផ្គុំឡើងវិញ")
        recon_text = str(analysis.get("reconstructed_text") or "")
        stitching_logic = analysis.get("stitching_logic") or []
        fragments = analysis.get("fragments") or []
        forensic_notes = str(analysis.get("forensic_notes") or "")

        frag_count_label = len(fragments) if fragments else len(piece_jpegs)

        # Send Image #1: Photorealistic Stitched Paper
        cap_1 = (
            f"🧩 រូបទី ១/២ — រូបភាពក្រដាសដែលបានផ្គុំតភ្ជាប់ឡើងវិញ ({stitch_engine})\n"
            f"📊 ភាពច្បាស់លាស់: {conf}% • បំណែកសរុប: {frag_count_label}"
        )
        bot.send_photo(chat_id, stitched_bytes, caption=cap_1, reply_to_message_id=message_id)

        # Send Image #2: Clean Reconstructed A4 Document Sheet (.png)
        cap_2 = (
            f"📄 រូបទី ២/២ — សន្លឹកឯកសារស្អាត A4 ({doc_title})\n"
            f"📌 ពាក្យក្នុង [...] = បំណែកបាត់ពិតប្រាកដដែលស្មានបំពេញ"
        )
        bot.send_photo(chat_id, sheet_bytes, caption=cap_2)

        # Build concise Fragment & Stitching Map section so user can verify every join (e.g. F3 + F1)
        stitch_lines: List[str] = []
        if isinstance(stitching_logic, list) and stitching_logic:
            for s in stitching_logic[:8]:
                stitch_lines.append(f"• {html.escape(str(s))}")
        elif forensic_notes:
            stitch_lines.append(f"• {html.escape(forensic_notes)}")

        rot_tags: List[str] = []
        for f in fragments[:10]:
            if isinstance(f, dict):
                fid = html.escape(str(f.get("id") or "?"))
                rot = int(f.get("rotation_needed") or 0)
                loc = html.escape(str(f.get("location") or ""))
                rot_tags.append(f"<code>{fid}</code>({loc + ', ' if loc else ''}បង្វិល {rot}°)")

        stitch_block = ""
        if stitch_lines or rot_tags:
            stitch_block = "\n\n🔗 <b>របៀបតភ្ជាប់បំណែកនីមួយៗ (Jigsaw Map):</b>\n"
            if rot_tags:
                stitch_block += "🧭 " + " | ".join(rot_tags) + "\n"
            if stitch_lines:
                stitch_block += "\n".join(stitch_lines)

        summary_msg = (
            f"🧩 <b>លទ្ធផលផ្គុំ និងស្ដារក្រដាសរហែក</b>\n"
            f"📌 <b>ចំណងជើង:</b> {html.escape(doc_title)}\n"
            f"📊 <b>កម្រិតភាពច្បាស់លាស់ (Confidence):</b> <b>{conf}%</b> ({frag_count_label} បំណែក • <code>{html.escape(vision_model)}</code>)\n\n"
            f"📝 <b>ខ្លឹមសារដែលផ្គុំត្រូវលំដាប់:</b>\n"
            f"<pre>{html.escape(recon_text[:2800])}</pre>"
            f"{stitch_block}\n\n"
            f"<i>💡 ចំណាំ៖ ពាក្យក្នុងសញ្ញា [...] គឺជាផ្នែកដែលបាត់បំណែកពិតប្រាកដហើយ AI ស្មានបំពេញតាមបរិបទ។</i>"
        )
        bot.send_message(chat_id, summary_msg, parse_mode="HTML")
        return True
    finally:
        for p in tmp_paths:
            _safe_remove(p)


def dispatch_restore_command(
    bot: Any,
    chat_id: int,
    message_id: Any,
    raw_text: str = "",
    photo: Any = None,
    document: Optional[Dict[str, Any]] = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
) -> bool:
    """
    Handles `/restore`, `/stitch`, instant photo+caption restore, or reply `/restore` to photo.
    """
    # Mode 1a: Photo directly attached with `/restore` or `ផ្គុំក្រដាស` caption
    if photo:
        best = photo[-1] if isinstance(photo, list) else photo
        fid = best.get("file_id") if isinstance(best, dict) else None
        if fid:
            clear_restore_session(chat_id)
            return run_torn_paper_reconstruction(bot, chat_id, message_id, [fid], user_hint=raw_text)

    # Mode 1b: Image document directly attached
    if isinstance(document, dict) and str(document.get("mime_type") or "").startswith("image/"):
        fid = document.get("file_id")
        if fid:
            clear_restore_session(chat_id)
            return run_torn_paper_reconstruction(bot, chat_id, message_id, [fid], user_hint=raw_text)

    # Mode 1c: User replied `/restore` to a photo or image document
    if isinstance(reply_to_msg, dict) and reply_to_msg:
        r_photo = reply_to_msg.get("photo")
        if r_photo:
            best = r_photo[-1] if isinstance(r_photo, list) else r_photo
            fid = best.get("file_id") if isinstance(best, dict) else None
            if fid:
                clear_restore_session(chat_id)
                return run_torn_paper_reconstruction(bot, chat_id, message_id, [fid], user_hint=raw_text)
        r_doc = reply_to_msg.get("document")
        if isinstance(r_doc, dict) and str(r_doc.get("mime_type") or "").startswith("image/"):
            fid = r_doc.get("file_id")
            if fid:
                clear_restore_session(chat_id)
                return run_torn_paper_reconstruction(bot, chat_id, message_id, [fid], user_hint=raw_text)

    # Mode 2: Start multi-photo / album collection session (1 to 10 pieces)
    start_restore_session(chat_id)
    guide_msg = (
        "🧩 <b>របៀបប្រើមុខងារផ្គុំ និងស្ដារក្រដាសរហែក (Torn Paper Reconstructor)</b>\n\n"
        "📸 សូមផ្ញើរូបថតបំណែកក្រដាសរហែកចូលមកឥឡូវនេះ (ចាប់ពី <b>១ ដល់ ១០ សន្លឹក</b> — អាចផ្ញើម្ដងមួយ ឬផ្ញើជា Album ព្រមគ្នា)។\n"
        "• ថតឱ្យចំ មានពន្លឺភ្លឺច្បាស់ និងឃើញគែមក្រដាសទាំងអស់\n"
        "• ពេលផ្ញើរូបគ្រប់ហើយ សូមចុចប៊ូតុង <b>«🧩 ផ្គុំក្រដាសឥឡូវនេះ»</b> ខាងក្រោម!\n\n"
        "💡 <i>គន្លឹះរហ័ស៖ លើកក្រោយអ្នកក៏អាចផ្ញើរូប ១ សន្លឹកភ្ជាប់ Caption ពាក្យ <code>ផ្គុំក្រដាស</code> ឬ <code>/restore</code> ដើម្បីឱ្យ Bot ផ្គុំភ្លាមៗបានដែរ!</i>"
    )
    bot.send_message(
        chat_id,
        guide_msg,
        reply_to_message_id=message_id,
        reply_markup=build_restore_keyboard(),
        parse_mode="HTML",
    )
    return True


def handle_restore_session_photo(
    bot: Any,
    chat_id: int,
    message_id: Any,
    file_id: str,
) -> bool:
    """
    Captures incoming photos when `chat_id` is in active `/restore` collection mode.
    Returns True if handled by the active restore session, False otherwise.
    """
    if not file_id or not is_restore_session_active(chat_id):
        return False

    count, limit_reached = add_piece_to_session(chat_id, file_id)
    if limit_reached and count >= MAX_RESTORE_PIECES:
        msg = (
            f"📸 បានទទួលបំណែកទី <b>{count}/{MAX_RESTORE_PIECES}</b> (គ្រប់ចំនួនអតិបរមាហើយ)!\n"
            "👉 សូមចុចប៊ូតុង <b>«🧩 ផ្គុំក្រដាសឥឡូវនេះ»</b> ដើម្បីចាប់ផ្ដើមផ្គុំឯកសារ។"
        )
    else:
        msg = (
            f"📸 បានទទួលបំណែកទី <b>{count}/{MAX_RESTORE_PIECES}</b>!\n"
            "ផ្ញើរូបបន្ថែម ឬចុចប៊ូតុង <b>«🧩 ផ្គុំក្រដាសឥឡូវនេះ»</b> ពេលរួចរាល់។"
        )
    bot.send_message(
        chat_id,
        msg,
        reply_to_message_id=message_id,
        reply_markup=build_restore_keyboard(),
        parse_mode="HTML",
    )
    return True


def handle_restore_callback(
    bot: Any,
    cq_id: str,
    data: str,
    chat_id: int,
    message_id: Any,
) -> bool:
    """Handles `restore:start`, `restore:run`, and `restore:cancel` inline button clicks."""
    if not data.startswith("restore:"):
        return False

    action = data.split(":", 1)[1].strip().lower()
    if action == "start":
        bot.answer_callback_query(cq_id, text="🧩 បើកមុខងារផ្គុំក្រដាសរហែក")
        dispatch_restore_command(bot, chat_id=chat_id, message_id=message_id, raw_text="/restore")
        return True

    if action == "cancel":
        clear_restore_session(chat_id)
        bot.answer_callback_query(cq_id, text="❌ បានបោះបង់")
        bot.send_message(
            chat_id,
            "❌ បានបោះបង់ការផ្គុំក្រដាសរហែកហើយ។ អ្នកអាចជជែក ឬប្រើមុខងារផ្សេងៗបានធម្មតា!",
        )
        return True

    if action == "run":
        sess = get_restore_session(chat_id)
        fids = list((sess or {}).get("file_ids") or [])
        if not fids:
            bot.answer_callback_query(cq_id, text="⚠️ សូមផ្ញើរូបបំណែកក្រដាសយ៉ាងតិច ១ សន្លឹកសិន!", show_alert=True)
            return True
        bot.answer_callback_query(cq_id, text=f"🧩 កំពុងផ្គុំ {len(fids)} សន្លឹក...")
        clear_restore_session(chat_id)
        run_torn_paper_reconstruction(bot, chat_id=chat_id, message_id=message_id, file_ids=fids)
        return True

    bot.answer_callback_query(cq_id)
    return True
