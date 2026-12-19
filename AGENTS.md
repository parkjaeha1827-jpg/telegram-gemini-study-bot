# Engineering & Zero-Regression Rules (`C:\Users\PC\DARA`)

Every developer or AI coding agent editing this repository **MUST** obey these rules strictly before committing or pushing code.

---

## 1. Protected Legacy Matrix (Do Not Break)

### A. Strictly Isolated Render Userbot (DO NOT TOUCH during Vercel Bot tasks)
- `personal_userbot.py`
- `requirements_userbot.txt`
- `owner_voice.mp3`
- Never stage, edit, or push Vercel Bot changes together with Render Userbot changes unless explicitly instructed.

### B. Core Vercel Bot Capabilities (Zero Regression Required)
1. **KaTeX Photo Solver**: Any plain homework photo (no command caption, no active feature session) **MUST** route to `self.solver.solve` and `_send_rendered_solution_or_text`.
2. **Album Claim Guard (`media_group_id`)**: Multi-photo albums with caption `/khmer`, `/science`, `/social`, `/math`, `/meeting`, `/essay`, `/ppt`, `/lesson`, `/restore` MUST claim `media_group_id` so uncaptioned photos `#2..N` are silently skipped and NEVER sent to KaTeX Solver.
3. **Lesson Plan & Document Generators**:
   - `/lesson` (`/ktk`), `/lesson_setup` (via `feature_router.py`)
   - `/science` (`/sci`, `/ktk_sci`), `/science_setup` (`science_lesson_engine.py`)
   - `/khmer` (`/kh`, `/omnan`, `/reading`), `/khmer_setup` (`khmer_reading_engine.py`)
   - `/social` (`/soc`, `/sangkom`), `/social_setup` (`social_studies_engine.py`)
   - `/math` (`/mt`, `/konit`), `/math_setup` (`math_lesson_engine.py`)
   - `/meeting` (`/meet`, `/minute`, `/knh`), `/meeting_setup` (`meeting_minutes_engine.py`)
   - `/essay` (`/somner`, `/teng`, `/taeng`) (`khmer_essay_engine.py`)
   - `/ppt` (`/slide`, `/slides`, `/pptx`), `/ppt_templates` (`/slides_list`, `/ppt_list`, `/templates`) (`ppt_slide_engine.py` + `assets/templates/*.pptx` + `template_catalog.json`)
4. **Menu, System & Recovery Commands**:
   - `/start`, `/help`, `/sync_menu` (`help_registry.py`)
   - `/vpn` (`vpn_registrar.py`), `/mode` & `/model`, `/keystatus` (`gemini_key_manager.py`)
   - `/restore` & `/stitch` (`torn_paper_reconstructor.py`), `/read` & `/voice` (`voice_reader_service.py`)
   - `/voices`, `/setvoice`, `/say`, `/clone` (`voice_clone.py`)
   - `/excel`, `/xlsx`, `/excelclear`, `/exceldone` (`excel_engine.py` including Google Sheets URL parsing)
   - Video Downloaders (YouTube, TikTok, Facebook, Pinterest, CapCut) & `/mp3` (`video_service.py`)
   - AI Helpers: `/img`, `/video`, `/weather`, `/setaddress`, `/autochat`, `/myid`, `/persona`, `/clear`, `/subjects`, `/about`
5. **Web Mini Apps & Vercel API Routes (`api/index.py` + `vercel.json`)**:
   - `/live` (`Cache-Control: no-store`), `/api/live-token`, `/api/live-khmer-turn`, `/api/chat-stream`
   - `/health` command, `/health-check`, `/api/health-ocr`, `/api/health-analyze`
   - `/api/proactive`, `/api/preview/<id>`, `/solution`, `/api/webhook`

---

## 2. Modular Architecture & Error Boundaries
1. **New Features Must Be Standalone Modules**: Place new feature logic in a dedicated `<feature>_service.py` / `<feature>_engine.py` module and declare `BOT_CAPABILITIES = [...]` so `help_registry.py` discovers it automatically for `/help` and `/sync_menu`.
2. **Plug Into `feature_router.py` (Stop Bloating `bot_core.py`)**: Register new commands, caption routes, ForceReply/session checks, and callback prefixes inside `feature_router.py` instead of adding new inline blocks into `bot_core.py`.
3. **Mandatory Per-Feature Error Boundaries**: Every feature import and handler call MUST be wrapped in its own `try / except Exception:` boundary. One failing feature may display a friendly error for itself, but MUST NEVER crash the webhook or block sibling features / KaTeX Solver.
4. **Zero Overlapping Callback Prefixes**: Every callback prefix must end with `:` (e.g., `ppt_tpl:`, `essay_doc:`). Never register a prefix that shadows another (checked automatically by `feature_router.audit_route_integrity()`).
5. **Backward-Compatible Shared Helpers**: Never rename or remove existing parameters from shared modules (`gemini_key_manager`, `clean_khmer_text`, `safe_khmer_filename`, `TypingIndicator`, `claim_media_group`, `parse_ppt_args`). Any new parameter MUST have a default value.

---

## 3. Vercel & Gemini API Safety Rules
1. **Keep Cold Starts Fast (< 1s)**: Never add eager top-level imports of heavy libraries (`PIL`, `pptx`, `docx`, `fpdf2`) in `api/index.py`, `bot_core.py`, or `feature_router.py`. Keep imports lazy inside functions.
2. **Never Add Heavy Libraries to `requirements.txt`**: Stay well below Vercel's 250 MB unzipped Lambda limit (no `opencv-python`, `torch`, `playwright`, `chromium`, etc.).
3. **Gemini API Compatibility**:
   - NEVER send `thinkingConfig` to `*-lite` models (triggers HTTP 400).
   - Use SSE streaming / bounded timeouts + shared thread-safe `gemini_key_manager` key rotation and never hardcode API keys.
4. **Temporary Files**: Write temp files ONLY to `tempfile.gettempdir()` / `/tmp/` and always clean up in `finally:`.

---

## 4. Mandatory Pre-Push Checklist
Before running `git push`:
1. Run offline regression checks:
   ```powershell
   .\.venv\Scripts\python.exe tests\test_regression_all.py
   ```
   (Or run `run_checks.bat` on Windows.)
2. All tests MUST pass 100% (`OK`). `.git/hooks/pre-push` blocks pushing if any regression test fails.
3. Whenever you add a new command, callback prefix, or web endpoint, add a corresponding offline test case in `tests/test_regression_all.py`.
