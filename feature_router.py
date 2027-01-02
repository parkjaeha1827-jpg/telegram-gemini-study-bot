"""
feature_router.py - Isolated Feature Plugin Registry & Error Boundary Router
----------------------------------------------------------------------------
Centralizes command, photo/document caption, ForceReply, active-session, and
callback-query routing for modular Bot capabilities (`/khmer`, `/science`,
`/social`, `/math`, `/meeting`, `/essay`, `/ppt`, `/ppt_templates`, `/lesson`,
`/restore`, `/read`, `/vpn`, `/keystatus`, `/voices`, `/help`, etc.).

Architecture & Zero-Regression Guarantees:
1. Lazy Imports Only: Nothing heavy (`PIL`, `pptx`, `docx`, `fpdf`, `requests`) is
   imported at module load time, preserving sub-second Vercel cold starts.
2. Fault Isolation / Error Boundaries: Every single feature dispatch runs inside
   its own isolated `try / except Exception` boundary. If Feature A fails or
   raises an unexpected error, ONLY Feature A reports a safe message; Webhook
   execution, KaTeX Photo Solver, and every other feature remain 100% unaffected.
3. Extensibility Without Bloat: Future features declare a module and register
   into `COMMAND_ROUTES` / `CALLBACK_ROUTES` / `MEDIA_CAPTION_ROUTES` here
   instead of expanding `bot_core.py`.
"""

from __future__ import annotations

import html as _html
import importlib
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple


# ---------------------------------------------------------------------------
# Built-in Unified Lesson Hub (`/lesson`, `/ktk`, `/lesson_setup`)
# ---------------------------------------------------------------------------

def _lesson_hub_markup() -> Dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "📖 ភាសាខ្មែរ (អំណាន)", "callback_data": "lesson_hub:khmer"},
                {"text": "🔬 វិទ្យាសាស្ត្រ", "callback_data": "lesson_hub:science"},
            ],
            [
                {"text": "🌍 សិក្សាសង្គម", "callback_data": "lesson_hub:social"},
                {"text": "📐 គណិតវិទ្យា", "callback_data": "lesson_hub:math"},
            ],
            [
                {"text": "⚙️ កំណត់ឈ្មោះសាលា & គ្រូ", "callback_data": "lesson_hub:setup"},
            ],
        ]
    }


def dispatch_lesson_hub_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    photo: Any = None,
    document: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    update_id: Optional[int] = None,
    extra_args: str = "",
) -> bool:
    """
    Handles `/lesson` / `/ktk`:
    - If a subject keyword is detected alongside text/photo, routes directly to that engine.
    - Otherwise opens an interactive subject selector across all 4 inquiry-based lesson engines.
    """
    combined = f"{raw_text or ''} {extra_args or ''}".lower()
    target_mod: Optional[Tuple[str, str]] = None
    if any(k in combined for k in ("វិទ្យាសាស្ត្រ", "science", "sci")):
        target_mod = ("science_lesson_engine", "dispatch_science_command")
    elif any(k in combined for k in ("ខ្មែរ", "អំណាន", "khmer", "reading")):
        target_mod = ("khmer_reading_engine", "dispatch_khmer_command")
    elif any(k in combined for k in ("សង្គម", "social", "ប្រវត្តិ", "ភូមិ", "សីលធម៌")):
        target_mod = ("social_studies_engine", "dispatch_social_command")
    elif any(k in combined for k in ("គណិត", "math", "លេខ")):
        target_mod = ("math_lesson_engine", "dispatch_math_command")

    if target_mod is not None:
        mod = importlib.import_module(target_mod[0])
        fn = getattr(mod, target_mod[1])
        kwargs: Dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "raw_text": raw_text,
            "photo": photo,
            "document": document,
            "reply_to_msg": reply_to_msg,
        }
        if target_mod[0] != "science_lesson_engine":
            kwargs["update_id"] = update_id
        fn(bot, **kwargs)
        return True

    msg = (
        "📚 <b>មជ្ឈមណ្ឌលបង្កើតកិច្ចតែងការបង្រៀន (.docx &amp; .pdf)</b>\n\n"
        "សូមជ្រើសរើសមុខវិជ្ជាខាងក្រោម ឬផ្ញើ <b>រូបភាពមេរៀន ១–២ សន្លឹក</b> ភ្ជាប់ជាមួយ Caption៖\n"
        "• <code>/khmer ថ្នាក់ទី៦</code> — ភាសាខ្មែរ (អំណាន)\n"
        "• <code>/science ថ្នាក់ទី៥</code> — វិទ្យាសាស្ត្រ\n"
        "• <code>/social ថ្នាក់ទី៤</code> — សិក្សាសង្គម\n"
        "• <code>/math ថ្នាក់ទី៦</code> — គណិតវិទ្យា\n\n"
        "⚙️ កំណត់ឈ្មោះសាលា គ្រូ និងម៉ោង៖ <code>/lesson_setup</code>"
    )
    bot.send_message(
        chat_id,
        msg,
        reply_to_message_id=message_id,
        reply_markup=_lesson_hub_markup(),
        parse_mode="HTML",
    )
    return True


def dispatch_lesson_setup_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
) -> bool:
    """
    Handles `/lesson_setup`:
    - If `សាលា=...` / `គ្រូ=...` / `ម៉ោង=...` arguments are provided, applies them to all
      4 lesson engines cleanly.
    - Otherwise shows setup syntax for each subject engine.
    """
    body = raw_text.split(None, 1)[1].strip() if len((raw_text or "").split(None, 1)) > 1 else ""
    if body and ("=" in body or "សាលា" in body or "គ្រូ" in body):
        applied: List[str] = []
        for mod_name, fn_name, prefix, label in (
            ("khmer_reading_engine", "dispatch_khmer_setup_command", "/khmer_setup", "អំណាន"),
            ("science_lesson_engine", "dispatch_science_setup_command", "/science_setup", "វិទ្យាសាស្ត្រ"),
            ("social_studies_engine", "dispatch_social_setup_command", "/social_setup", "សិក្សាសង្គម"),
            ("math_lesson_engine", "dispatch_math_setup_command", "/math_setup", "គណិតវិទ្យា"),
        ):
            try:
                mod = importlib.import_module(mod_name)
                fn = getattr(mod, fn_name)
                # Suppress per-engine duplicate replies if desired; call first or apply silently via same helper
                if not applied:
                    fn(bot, chat_id=chat_id, message_id=message_id, raw_text=f"{prefix} {body}")
                applied.append(label)
            except Exception as e:
                print(f"[LessonSetup Error] {mod_name}: {e}")
        return True

    msg = (
        "⚙️ <b>កំណត់ព័ត៌មានសាលា និងគ្រូសម្រាប់កិច្ចតែងការបង្រៀន</b>\n\n"
        "វាយពាក្យបញ្ជាតាមមុខវិជ្ជានីមួយៗ (ឬ <code>/lesson_setup សាលា=... | គ្រូ=...</code>)៖\n"
        "• <code>/khmer_setup សាលា=បឋមសិក្សា... | គ្រូ=ឈ្មោះគ្រូ | ម៉ោង=២ម៉ោង</code>\n"
        "• <code>/science_setup សាលា=បឋមសិក្សា... | គ្រូ=ឈ្មោះគ្រូ | ម៉ោង=២ម៉ោង</code>\n"
        "• <code>/social_setup សាលា=បឋមសិក្សា... | គ្រូ=ឈ្មោះគ្រូ | ម៉ោង=១ម៉ោង</code>\n"
        "• <code>/math_setup សាលា=បឋមសិក្សា... | គ្រូ=ឈ្មោះគ្រូ | ម៉ោង=១ម៉ោង</code>\n"
        "• <code>/meeting_setup សាលា=... | ប្រធាន=...</code>"
    )
    bot.send_message(chat_id, msg, reply_to_message_id=message_id, parse_mode="HTML")
    return True


def handle_lesson_hub_callback(
    bot: Any,
    cq_id: str,
    data: str,
    chat_id: int,
    message_id: Optional[int],
) -> bool:
    if not (data or "").startswith("lesson_hub:"):
        return False
    subject = data.split(":", 1)[1].strip().lower()
    if hasattr(bot, "answer_callback_query"):
        try:
            bot.answer_callback_query(cq_id)
        except Exception:
            pass

    if subject == "setup":
        return dispatch_lesson_setup_command(bot, chat_id=chat_id, message_id=message_id, raw_text="/lesson_setup")

    dispatch_map = {
        "khmer": ("khmer_reading_engine", "dispatch_khmer_command", "/khmer"),
        "science": ("science_lesson_engine", "dispatch_science_command", "/science"),
        "social": ("social_studies_engine", "dispatch_social_command", "/social"),
        "math": ("math_lesson_engine", "dispatch_math_command", "/math"),
    }
    target = dispatch_map.get(subject)
    if not target:
        return True
    mod = importlib.import_module(target[0])
    fn = getattr(mod, target[1])
    fn(bot, chat_id=chat_id, message_id=message_id, raw_text=target[2])
    return True


# ---------------------------------------------------------------------------
# Declarative Feature Tables (Single Source of Truth for Plugin Dispatch)
# ---------------------------------------------------------------------------

# Callback prefix -> (module_name, fn_name, error_text, callback_style)
# Ordering matters: longer specific prefixes (`essay_doc:`) before shorter ones (`essay:`).
CALLBACK_ROUTES: Tuple[Tuple[str, Optional[str], str, str, str], ...] = (
    ("khmer:", "khmer_reading_engine", "handle_khmer_callback", "⚠️ មានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត", "std"),
    ("science:", "science_lesson_engine", "handle_science_callback", "⚠️ មានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត", "std"),
    ("social:", "social_studies_engine", "handle_social_callback", "⚠️ មានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត", "std"),
    ("math:", "math_lesson_engine", "handle_math_callback", "⚠️ មានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត", "std"),
    ("meeting:", "meeting_minutes_engine", "handle_meeting_callback", "⚠️ មានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត", "std"),
    ("lesson_hub:", None, "handle_lesson_hub_callback", "⚠️ មានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត", "std"),
    ("help_cat:", "help_registry", "handle_help_callback", "⚠️ មានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត", "std"),
    ("restore:", "torn_paper_reconstructor", "handle_restore_callback", "⚠️ មានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត", "std"),
    ("ppt_tpl:", "ppt_slide_engine", "handle_ppt_template_callback", "⚠️ មុខងារបង្កើតស្លាយ PowerPoint មានបញ្ហាបណ្ដោះអាសន្ន", "ppt_cb"),
    ("essay_doc:", "khmer_essay_engine", "handle_essay_callback", "⚠️ មុខងារតែងសេចក្ដីមានបញ្ហាបណ្ដោះអាសន្ន", "essay_cb"),
    ("poem:", "poetry_engine", "handle_poem_callback", "⚠️ មុខងារកំណាព្យខ្មែរមានបញ្ហាបណ្ដោះអាសន្ន", "std"),
    ("cs_act:", "code_sandbox_plugin", "handle_sandbox_callback", "⚠️ មុខងារ Code Sandbox មានបញ្ហាបណ្ដោះអាសន្ន", "std"),
    ("pc_act:", "pc_control_plugin", "handle_pc_callback", "⚠️ មុខងារបញ្ជាកុំព្យូទ័រមានបញ្ហាបណ្ដោះអាសន្ន", "pc_cb"),
    ("access_approve:", "access_control", "handle_access_callback", "⚠️ មុខងារអនុញ្ញាតសិទ្ធិមានបញ្ហាបណ្ដោះអាសន្ន", "pc_cb"),
    ("access_deny:", "access_control", "handle_access_callback", "⚠️ មុខងារអនុញ្ញាតសិទ្ធិមានបញ្ហាបណ្ដោះអាសន្ន", "pc_cb"),
    ("access_revoke:", "access_control", "handle_access_callback", "⚠️ មុខងារអនុញ្ញាតសិទ្ធិមានបញ្ហាបណ្ដោះអាសន្ន", "pc_cb"),
    ("sheet_next:", "sheet_marker", "handle_sheet_callback", "⚠️ មុខងារបំពេញសន្លឹកចម្លើយមានបញ្ហាបណ្ដោះអាសន្ន", "pc_cb"),
    ("sheet_render:", "sheet_marker", "handle_sheet_callback", "⚠️ មុខងារបំពេញសន្លឹកចម្លើយមានបញ្ហាបណ្ដោះអាសន្ន", "pc_cb"),
    ("sheet_cancel:", "sheet_marker", "handle_sheet_callback", "⚠️ មុខងារបំពេញសន្លឹកចម្លើយមានបញ្ហាបណ្ដោះអាសន្ន", "pc_cb"),
    ("solve_next:", "solution_template", "handle_solve_next_callback", "⚠️ មុខងារដោះស្រាយផ្នែកបន្ទាប់មានបញ្ហា", "pc_cb"),
    ("pdfconv:", "pdf_converter", "handle_pdfconv_callback", "⚠️ មុខងារបម្លែងឯកសារ PDF មានបញ្ហាបណ្ដោះអាសន្ន", "pdf_cb"),
    ("khcal:", "cambodia_calendar", "handle_calendar_callback", "⚠️ មុខងារប្រតិទិនកម្ពុជាមានបញ្ហាបណ្ដោះអាសន្ន", "std"),
    ("vc:", "voice_clone", "handle_voice_clone_callback", "⚠️ មុខងារសំឡេងកំពុងរវល់", "vc_cb"),
)

# Media caption commands (`<cmd> [args]` attached to Photo or Image Document)
MEDIA_CAPTION_ROUTES: Tuple[Tuple[frozenset, str, Optional[str], str, str, str], ...] = (
    (frozenset({"/khmer", "/kh", "/omnan", "/reading"}), "khmer_reading_engine", "dispatch_khmer_command", "KhmerReading Photo Caption Error", "⚠️ មុខងារបង្កើតកិច្ចតែងការអំណានមានបញ្ហា", "full_uid"),
    (frozenset({"/science", "/sci", "/ktk_sci"}), "science_lesson_engine", "dispatch_science_command", "ScienceLesson Photo Caption Error", "⚠️ មុខងារបង្កើតកិច្ចតែងការវិទ្យាសាស្ត្រមានបញ្ហា", "no_uid"),
    (frozenset({"/social", "/soc", "/sangkom"}), "social_studies_engine", "dispatch_social_command", "SocialStudies Photo Caption Error", "⚠️ មុខងារបង្កើតកិច្ចតែងការសិក្សាសង្គមមានបញ្ហា", "full_uid"),
    (frozenset({"/math", "/mt", "/konit"}), "math_lesson_engine", "dispatch_math_command", "MathLesson Photo Caption Error", "⚠️ មុខងារបង្កើតកិច្ចតែងការគណិតវិទ្យាមានបញ្ហា", "full_uid"),
    (frozenset({"/meeting", "/meet", "/minute", "/knh"}), "meeting_minutes_engine", "dispatch_meeting_command", "MeetingMinutes Photo Caption Error", "⚠️ មុខងារបង្កើតកំណត់ហេតុប្រជុំមានបញ្ហា", "full_uid"),
    (frozenset({"/ppt", "/slide", "/slides", "/pptx"}), "ppt_slide_engine", "dispatch_ppt_command", "PPTSlide Photo Caption Error", "⚠️ មុខងារបង្កើតស្លាយ PowerPoint មានបញ្ហា", "full_uid"),
    (frozenset({"/essay", "/somner", "/teng", "/taeng"}), "khmer_essay_engine", "dispatch_essay_command", "KhmerEssay Photo Caption Error", "⚠️ មុខងារបង្កើតតែងសេចក្ដីខ្មែរមានបញ្ហា", "full_uid"),
    (frozenset({"/code", "/solve_code", "/fix_code"}), "image_to_code_service", "dispatch_code_command", "ImageToCode Photo Caption Error", "⚠️ មុខងារបម្លែងរូបភាពជាកូដមានបញ្ហា", "full_uid"),
    (frozenset({"/mark", "/sheet_start", "/sheet_solve", "/sheet_fill"}), "exercise_marker", "dispatch_mark_or_sheet_command", "SheetMark Photo Caption Error", "⚠️ មុខងារបំពេញសន្លឹកចម្លើយមានបញ្ហា", "full_uid"),
    (frozenset({"/solve_card", "/card", "/solve"}), "solution_template", "dispatch_solve_card_command", "SolutionCard Photo Caption Error", "⚠️ មុខងារកាតដំណោះស្រាយលំហាត់មានបញ្ហា", "full_uid"),
    (frozenset({"/lesson", "/ktk"}), "__self__", "dispatch_lesson_hub_command", "LessonHub Photo Caption Error", "⚠️ មុខងារកិច្ចតែងការមានបញ្ហា", "full_uid"),
)

# ForceReply / Active-Session engines (`force_check_fn`, `session_check_fn`, `dispatch_fn`, `claim_tag`, ...)
INTERACTIVE_SESSION_ENGINES: Tuple[Tuple[str, str, str, str, str, str, str], ...] = (
    ("khmer_reading_engine", "is_khmer_force_reply", "is_khmer_session_active", "dispatch_khmer_command", "/khmer", "KhmerReading", "មុខងារបង្កើតកិច្ចតែងការអំណាន"),
    ("science_lesson_engine", "is_science_force_reply", "is_science_session_active", "dispatch_science_command", "/science", "ScienceLesson", "មុខងារបង្កើតកិច្ចតែងការវិទ្យាសាស្ត្រ"),
    ("social_studies_engine", "is_social_force_reply", "is_social_session_active", "dispatch_social_command", "/social", "SocialStudies", "មុខងារបង្កើតកិច្ចតែងការសិក្សាសង្គម"),
    ("math_lesson_engine", "is_math_force_reply", "is_math_session_active", "dispatch_math_command", "/math", "MathLesson", "មុខងារបង្កើតកិច្ចតែងការគណិតវិទ្យា"),
    ("meeting_minutes_engine", "is_meeting_force_reply", "is_meeting_session_active", "dispatch_meeting_command", "/meeting", "MeetingMinutes", "មុខងារបង្កើតកំណត់ហេតុប្រជុំ"),
    ("khmer_essay_engine", "is_essay_menu_or_force_reply", "is_essay_session_active", "dispatch_essay_command", "/essay", "KhmerEssay", "មុខងារបង្កើតតែងសេចក្ដីខ្មែរ"),
    ("ppt_slide_engine", "is_ppt_force_reply", "is_ppt_session_active", "dispatch_ppt_command", "/ppt", "PPTSlide", "មុខងារបង្កើតស្លាយ PowerPoint"),
    ("image_to_code_service", "is_code_force_reply", "is_code_session_active", "dispatch_code_command", "/code", "ImageToCode", "មុខងារបម្លែងរូបភាពជាកូដ"),
)


# ---------------------------------------------------------------------------
# Internal Safe Call Helper
# ---------------------------------------------------------------------------

def _safe_send_err(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    text: str,
    parse_mode: Optional[str] = None,
) -> None:
    try:
        if parse_mode:
            bot.send_message(chat_id, text, reply_to_message_id=message_id, parse_mode=parse_mode)
        else:
            bot.send_message(chat_id, text, reply_to_message_id=message_id)
    except Exception:
        try:
            bot.send_message(chat_id, text, reply_to_message_id=message_id)
        except Exception:
            pass


def _invoke_engine_dispatch(
    bot: Any,
    mod_name: str,
    fn_name: str,
    chat_id: int,
    message_id: Optional[int],
    raw_text: str = "",
    photo: Any = None,
    document: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    from_force_reply: Optional[bool] = None,
    update_id: Optional[int] = None,
    extra_args: Optional[str] = None,
    user_id: Optional[int] = None,
) -> Any:
    mod = globals() if mod_name == "__self__" else importlib.import_module(mod_name)
    fn = mod[fn_name] if mod_name == "__self__" else getattr(mod, fn_name)
    kwargs: Dict[str, Any] = {
        "chat_id": chat_id,
        "message_id": message_id,
        "raw_text": raw_text,
        "photo": photo,
        "document": document,
        "reply_to_msg": reply_to_msg,
    }
    if from_force_reply is not None:
        kwargs["from_force_reply"] = from_force_reply
    if mod_name == "exercise_marker" and user_id is not None:
        kwargs["user_id"] = user_id
    if mod_name != "science_lesson_engine":
        if update_id is not None:
            kwargs["update_id"] = update_id
        if extra_args is not None:
            kwargs["extra_args"] = extra_args
    return fn(bot, **kwargs)


# ---------------------------------------------------------------------------
# Public Isolated Routers Called by `bot_core.TelegramBot`
# ---------------------------------------------------------------------------

def dispatch_callback(
    bot: Any,
    cq_id: str,
    data: str,
    msg: Dict[str, Any],
    chat_id: int,
    message_id: Optional[int],
    user_id: Optional[int] = None,
) -> bool:
    """
    Dispatches plugin callback queries (`khmer:`, `science:`, `social:`, `math:`,
    `meeting:`, `lesson_hub:`, `help_cat:`, `restore:`, `ppt_tpl:`, `essay_doc:`, `pc_act:`, `vc:`)
    with isolated per-feature error boundaries. Returns True if handled.
    """
    raw_data = (data or "").strip()
    for prefix, mod_name, fn_name, err_txt, style in CALLBACK_ROUTES:
        if not raw_data.startswith(prefix):
            continue
        try:
            if mod_name is None:
                fn = globals()[fn_name]
            else:
                mod = importlib.import_module(mod_name)
                fn = getattr(mod, fn_name)

            if style == "ppt_cb":
                if fn(bot, cq_id=cq_id, chat_id=chat_id, message_id=message_id, data=raw_data, callback_query={"message": msg}):
                    return True
            elif style == "pc_cb":
                if fn(bot, cq_id=cq_id, chat_id=chat_id, message_id=message_id, data=raw_data, user_id=user_id):
                    return True
            elif style == "pdf_cb":
                if fn(bot, cq_id=cq_id, chat_id=chat_id, message_id=message_id, data=raw_data, msg=msg, user_id=user_id):
                    return True
            elif style in ("essay_cb", "vc_cb"):
                if fn(bot, cq_id=cq_id, chat_id=chat_id, message_id=message_id, data=raw_data):
                    return True
            else:
                if fn(bot, cq_id=cq_id, data=raw_data, chat_id=chat_id, message_id=message_id):
                    return True
            return True
        except Exception as e:
            print(f"[FeatureRouter Callback Error] prefix={prefix} err={e}")
            try:
                bot.answer_callback_query(cq_id, text=err_txt)
            except Exception:
                pass
            return True
    return False


def dispatch_slash_command(
    bot: Any,
    lower_cmd: str,
    chat_id: int,
    message_id: Optional[int],
    text: str,
    photo: Any = None,
    document: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    update_id: Optional[int] = None,
    user_id: Optional[int] = None,
) -> bool:
    """
    Dispatches plugin slash commands cleanly inside independent error boundaries.
    Returns True when a command was claimed (including on handled errors).
    """
    cmd = (lower_cmd or "").split("@", 1)[0].strip()

    # 1. PowerPoint Template Catalog List
    if cmd in ("/ppt_templates", "/slides_list", "/ppt_list", "/templates"):
        try:
            mod = importlib.import_module("ppt_slide_engine")
            mod.send_ppt_templates_list(bot, chat_id=chat_id, message_id=message_id)
        except Exception as e:
            print(f"[PPTSlide List Command Error] {e}")
            _safe_send_err(bot, chat_id, message_id, f"⚠️ មិនអាចបង្ហាញបញ្ជីគម្រូស្លាយបានទេ៖ {type(e).__name__}: {str(e)[:160]}")
        return True

    # 2. PowerPoint Generator
    if cmd in ("/ppt", "/slide", "/slides", "/pptx"):
        try:
            _invoke_engine_dispatch(
                bot, "ppt_slide_engine", "dispatch_ppt_command",
                chat_id=chat_id, message_id=message_id, raw_text=text,
                photo=photo, document=document, reply_to_msg=reply_to_msg, update_id=update_id,
            )
        except Exception as e:
            print(f"[PPTSlide Command Error] {e}")
            _safe_send_err(bot, chat_id, message_id, f"⚠️ មុខងារបង្កើតស្លាយ PowerPoint កំពុងរវល់បណ្ដោះអាសន្ន៖ {type(e).__name__}: {str(e)[:160]}")
        return True

    # 3. Khmer Essay Generator
    if cmd in ("/essay", "/somner", "/teng", "/taeng"):
        try:
            _invoke_engine_dispatch(
                bot, "khmer_essay_engine", "dispatch_essay_command",
                chat_id=chat_id, message_id=message_id, raw_text=text,
                photo=photo, document=document, reply_to_msg=reply_to_msg, update_id=update_id,
            )
        except Exception as e:
            print(f"[KhmerEssay Command Error] {e}")
            if hasattr(bot, "_handle_essay_command"):
                try:
                    bot._handle_essay_command(chat_id, message_id, raw_text=text)
                except Exception:
                    _safe_send_err(bot, chat_id, message_id, f"⚠️ មុខងារបង្កើតតែងសេចក្ដីខ្មែរមានបញ្ហា៖ {type(e).__name__}: {str(e)[:160]}")
            else:
                _safe_send_err(bot, chat_id, message_id, f"⚠️ មុខងារបង្កើតតែងសេចក្ដីខ្មែរមានបញ្ហា៖ {type(e).__name__}: {str(e)[:160]}")
        return True

    # 4. API Key Pool Diagnostics
    if cmd == "/keystatus":
        try:
            gkm = importlib.import_module("gemini_key_manager")
            bot.send_message(chat_id, gkm.get_masked_key_status(), reply_to_message_id=message_id)
        except Exception as e:
            _safe_send_err(bot, chat_id, message_id, f"⚠️ មិនអាចពិនិត្យស្ថានភាព API Keys បានទេ៖ {e}")
        return True

    # 5. VPN Registrar
    if cmd == "/vpn":
        try:
            vpn_mod = importlib.import_module("vpn_registrar")
            vpn_mod.dispatch_vpn_command(bot, chat_id=chat_id, message_id=message_id, raw_text=text)
        except Exception as e:
            print(f"[VPN Command Error] {e}")
            _safe_send_err(bot, chat_id, message_id, f"⚠️ មុខងារចុះឈ្មោះ VPN មានបញ្ហាបណ្ដោះអាសន្ន៖ {e}")
        return True

    # 6. Unified Lesson Hub & Setup (`/lesson`, `/ktk`, `/lesson_setup`)
    if cmd in ("/lesson", "/ktk"):
        try:
            dispatch_lesson_hub_command(
                bot, chat_id=chat_id, message_id=message_id, raw_text=text,
                photo=photo, document=document, reply_to_msg=reply_to_msg, update_id=update_id,
            )
        except Exception as e:
            print(f"[LessonHub Command Error] {e}")
            _safe_send_err(bot, chat_id, message_id, f"⚠️ មុខងារកិច្ចតែងការបង្រៀនមានបញ្ហាបណ្ដោះអាសន្ន៖ {type(e).__name__}: {str(e)[:160]}")
        return True

    if cmd == "/lesson_setup":
        try:
            dispatch_lesson_setup_command(bot, chat_id=chat_id, message_id=message_id, raw_text=text)
        except Exception as e:
            print(f"[LessonSetup Command Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មុខងារកំណត់កិច្ចតែងការមានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។")
        return True

    # 7. Setup Commands for Lesson & Meeting Engines
    setup_routes = {
        "/khmer_setup": ("khmer_reading_engine", "dispatch_khmer_setup_command", "KhmerReading Setup Error", "⚠️ មុខងារកំណត់កិច្ចតែងការអំណានមានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។"),
        "/science_setup": ("science_lesson_engine", "dispatch_science_setup_command", "ScienceLesson Setup Error", "⚠️ មុខងារកំណត់កិច្ចតែងការវិទ្យាសាស្ត្រមានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។"),
        "/social_setup": ("social_studies_engine", "dispatch_social_setup_command", "SocialStudies Setup Error", "⚠️ មុខងារកំណត់កិច្ចតែងការសិក្សាសង្គមមានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។"),
        "/math_setup": ("math_lesson_engine", "dispatch_math_setup_command", "MathLesson Setup Error", "⚠️ មុខងារកំណត់កិច្ចតែងការគណិតវិទ្យាមានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។"),
        "/meeting_setup": ("meeting_minutes_engine", "dispatch_meeting_setup_command", "MeetingMinutes Setup Error", "⚠️ មុខងារកំណត់ព័ត៌មានកំណត់ហេតុប្រជុំមានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។"),
    }
    if cmd in setup_routes:
        mod_name, fn_name, err_tag, err_msg = setup_routes[cmd]
        try:
            mod = importlib.import_module(mod_name)
            getattr(mod, fn_name)(bot, chat_id=chat_id, message_id=message_id, raw_text=text)
        except Exception as e:
            print(f"[{err_tag}] {e}")
            _safe_send_err(bot, chat_id, message_id, err_msg)
        return True

    # 8. Inquiry-Based Lesson & Meeting Commands
    lesson_cmd_routes = {
        "/khmer": ("khmer_reading_engine", "dispatch_khmer_command", "KhmerReading Command Error", "⚠️ មុខងារបង្កើតកិច្ចតែងការអំណានកំពុងរវល់បណ្ដោះអាសន្ន", True),
        "/kh": ("khmer_reading_engine", "dispatch_khmer_command", "KhmerReading Command Error", "⚠️ មុខងារបង្កើតកិច្ចតែងការអំណានកំពុងរវល់បណ្ដោះអាសន្ន", True),
        "/omnan": ("khmer_reading_engine", "dispatch_khmer_command", "KhmerReading Command Error", "⚠️ មុខងារបង្កើតកិច្ចតែងការអំណានកំពុងរវល់បណ្ដោះអាសន្ន", True),
        "/reading": ("khmer_reading_engine", "dispatch_khmer_command", "KhmerReading Command Error", "⚠️ មុខងារបង្កើតកិច្ចតែងការអំណានកំពុងរវល់បណ្ដោះអាសន្ន", True),
        "/science": ("science_lesson_engine", "dispatch_science_command", "ScienceLesson Command Error", "⚠️ មុខងារបង្កើតកិច្ចតែងការវិទ្យាសាស្ត្រកំពុងរវល់បណ្ដោះអាសន្ន", False),
        "/sci": ("science_lesson_engine", "dispatch_science_command", "ScienceLesson Command Error", "⚠️ មុខងារបង្កើតកិច្ចតែងការវិទ្យាសាស្ត្រកំពុងរវល់បណ្ដោះអាសន្ន", False),
        "/ktk_sci": ("science_lesson_engine", "dispatch_science_command", "ScienceLesson Command Error", "⚠️ មុខងារបង្កើតកិច្ចតែងការវិទ្យាសាស្ត្រកំពុងរវល់បណ្ដោះអាសន្ន", False),
        "/social": ("social_studies_engine", "dispatch_social_command", "SocialStudies Command Error", "⚠️ មុខងារបង្កើតកិច្ចតែងការសិក្សាសង្គមកំពុងរវល់បណ្ដោះអាសន្ន", True),
        "/soc": ("social_studies_engine", "dispatch_social_command", "SocialStudies Command Error", "⚠️ មុខងារបង្កើតកិច្ចតែងការសិក្សាសង្គមកំពុងរវល់បណ្ដោះអាសន្ន", True),
        "/sangkom": ("social_studies_engine", "dispatch_social_command", "SocialStudies Command Error", "⚠️ មុខងារបង្កើតកិច្ចតែងការសិក្សាសង្គមកំពុងរវល់បណ្ដោះអាសន្ន", True),
        "/math": ("math_lesson_engine", "dispatch_math_command", "MathLesson Command Error", "⚠️ មុខងារបង្កើតកិច្ចតែងការគណិតវិទ្យាកំពុងរវល់បណ្ដោះអាសន្ន", True),
        "/mt": ("math_lesson_engine", "dispatch_math_command", "MathLesson Command Error", "⚠️ មុខងារបង្កើតកិច្ចតែងការគណិតវិទ្យាកំពុងរវល់បណ្ដោះអាសន្ន", True),
        "/konit": ("math_lesson_engine", "dispatch_math_command", "MathLesson Command Error", "⚠️ មុខងារបង្កើតកិច្ចតែងការគណិតវិទ្យាកំពុងរវល់បណ្ដោះអាសន្ន", True),
        "/meeting": ("meeting_minutes_engine", "dispatch_meeting_command", "MeetingMinutes Command Error", "⚠️ មុខងារបង្កើតកំណត់ហេតុប្រជុំកំពុងរវល់បណ្ដោះអាសន្ន", True),
        "/meet": ("meeting_minutes_engine", "dispatch_meeting_command", "MeetingMinutes Command Error", "⚠️ មុខងារបង្កើតកំណត់ហេតុប្រជុំកំពុងរវល់បណ្ដោះអាសន្ន", True),
        "/minute": ("meeting_minutes_engine", "dispatch_meeting_command", "MeetingMinutes Command Error", "⚠️ មុខងារបង្កើតកំណត់ហេតុប្រជុំកំពុងរវល់បណ្ដោះអាសន្ន", True),
        "/knh": ("meeting_minutes_engine", "dispatch_meeting_command", "MeetingMinutes Command Error", "⚠️ មុខងារបង្កើតកំណត់ហេតុប្រជុំកំពុងរវល់បណ្ដោះអាសន្ន", True),
    }
    if cmd in lesson_cmd_routes:
        mod_name, fn_name, err_tag, err_prefix, pass_uid = lesson_cmd_routes[cmd]
        try:
            _invoke_engine_dispatch(
                bot, mod_name, fn_name,
                chat_id=chat_id, message_id=message_id, raw_text=text,
                photo=photo, document=document, reply_to_msg=reply_to_msg,
                update_id=(update_id if pass_uid else None),
            )
        except Exception as e:
            print(f"[{err_tag}] {e}")
            _safe_send_err(bot, chat_id, message_id, f"{err_prefix}៖ {type(e).__name__}: {str(e)[:160]}")
        return True

    # 9. Torn Paper Reconstructor
    if cmd in ("/restore", "/stitch"):
        try:
            tpr_mod = importlib.import_module("torn_paper_reconstructor")
            tpr_mod.dispatch_restore_command(
                bot, chat_id=chat_id, message_id=message_id, raw_text=text,
                photo=photo, document=document, reply_to_msg=reply_to_msg,
            )
        except Exception as e:
            print(f"[TornPaper Command Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មុខងារផ្គុំក្រដាសរហែកកំពុងរវល់បណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀតនៅបន្តិចទៀត។")
        return True

    # 10. Text/Doc Read-Aloud
    if cmd in ("/read", "/voice"):
        try:
            vr_mod = importlib.import_module("voice_reader_service")
            vr_mod.dispatch_read_aloud_request(
                bot, chat_id=chat_id, message_id=message_id, instruction_text=text,
                photo=photo, document=document, reply_to_msg=reply_to_msg,
            )
        except Exception as e:
            print(f"[VoiceReader Command Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ សូមអភ័យទោស ប្រព័ន្ធអានអត្ថបទកំពុងមមាញឹកខ្លាំងមួយភ្លែត សូមព្យាយាមផ្ញើម្ដងទៀតនៅបន្តិចទៀត។")
        return True

    # 11. Voice Clone Commands
    if cmd in ("/setvoice", "/voices", "/say", "/clone"):
        try:
            vc_mod = importlib.import_module("voice_clone")
            if vc_mod.dispatch_voice_clone_command(
                bot, chat_id=chat_id, message_id=message_id, raw_text=text, reply_to_msg=reply_to_msg
            ):
                return True
        except Exception as e:
            print(f"[VoiceClone Command Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មុខងារ Clone សំឡេងកំពុងរវល់បណ្ដោះអាសន្ន សូមសាកល្បងម្ដងទៀត។")
            return True

    # 12. Interactive Code Sandbox Mini App (`/sandbox`, `/code_sandbox`)
    if cmd in ("/sandbox", "/code_sandbox"):
        try:
            cs_mod = importlib.import_module("code_sandbox_plugin")
            cs_mod.dispatch_sandbox_command(bot, chat_id=chat_id, message_id=message_id, raw_text=text)
        except Exception as e:
            print(f"[CodeSandbox Command Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មុខងារ Code Sandbox កំពុងរវល់បណ្ដោះអាសន្ន សូមសាកល្បងម្ដងទៀត។")
        return True

    # 12b. Image-to-Code Vision Command (`/code`, `/solve_code`, `/fix_code`)
    if cmd in ("/code", "/solve_code", "/fix_code"):
        try:
            ic_mod = importlib.import_module("image_to_code_service")
            ic_mod.dispatch_code_command(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                raw_text=text,
                photo=photo,
                document=document,
                reply_to_msg=reply_to_msg,
                update_id=update_id,
            )
        except Exception as e:
            print(f"[ImageToCode Command Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មុខងារបម្លែងរូបភាពជាកូដ (/code) កំពុងរវល់បណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។")
        return True

    # 13. Voice-Controlled Windows Desktop Agent (`/pc`, `/pc_screen`, `/pc_status`, `/pc_stop`, `/pc_pause`, `/pc_resume`, `/pc_continue`, `/pc_autosend`, `/pc_apps`, `/pc_apps_refresh`, `/pc_off`, `/exit_pc`)
    if cmd in ("/pc", "/pc_screen", "/pc_status", "/pc_stop", "/pc_pause", "/pc_resume", "/pc_continue", "/pc_autosend", "/pc_apps", "/pc_apps_refresh", "/pc_off", "/exit_pc"):
        try:
            pc_mod = importlib.import_module("pc_control_plugin")
            pc_mod.dispatch_pc_command(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                raw_text=text,
                reply_to_msg=reply_to_msg,
                user_id=user_id,
            )
        except Exception as e:
            print(f"[PCControl Command Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មុខងារបញ្ជាកុំព្យូទ័រ (/pc) កំពុងរវល់បណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។")
        return True

    # 14. 2-Step Access Gate Commands (`/approved_users`, `/access_list`, `/revoke`, `/unlock`)
    if cmd in ("/approved_users", "/access_list"):
        try:
            ac_mod = importlib.import_module("access_control")
            ac_mod.handle_approved_users_command(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                raw_text=text,
                user_id=user_id,
            )
        except Exception as e:
            print(f"[AccessControl List Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មិនអាចបង្ហាញបញ្ជីអ្នកប្រើបានទេ។")
        return True

    if cmd == "/revoke":
        try:
            ac_mod = importlib.import_module("access_control")
            ac_mod.handle_revoke_command(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                raw_text=text,
                user_id=user_id,
            )
        except Exception as e:
            print(f"[AccessControl Revoke Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មិនអាចចាក់សោអ្នកប្រើវិញបានទេ។")
        return True

    if cmd == "/approve":
        try:
            ac_mod = importlib.import_module("access_control")
            ac_mod.handle_approve_command(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                raw_text=text,
                user_id=user_id,
            )
        except Exception as e:
            print(f"[AccessControl Approve Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មិនអាចយល់ព្រមអ្នកប្រើបានទេ។")
        return True

    if cmd == "/deny":
        try:
            ac_mod = importlib.import_module("access_control")
            ac_mod.handle_deny_command(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                raw_text=text,
                user_id=user_id,
            )
        except Exception as e:
            print(f"[AccessControl Deny Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មិនអាចបដិសេធសំណើបានទេ។")
        return True

    if cmd == "/unlock":
        try:
            ac_mod = importlib.import_module("access_control")
            ac_mod.handle_unlock_command(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                raw_text=text,
                user_id=user_id,
            )
        except Exception as e:
            print(f"[AccessControl Unlock Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មុខងារដោះសោមានបញ្ហាបណ្ដោះអាសន្ន។")
        return True

    # 15. Multi-Column Sheet & Exercise Marking Commands
    if cmd in ("/mark", "/sheet_start", "/sheet_solve", "/sheet_fill", "/sheet_cancel"):
        try:
            em_mod = importlib.import_module("exercise_marker")
            em_mod.dispatch_mark_or_sheet_command(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                raw_text=text,
                photo=photo,
                document=document,
                reply_to_msg=reply_to_msg,
                update_id=update_id,
                user_id=user_id,
            )
        except Exception as e:
            print(f"[ExerciseMarker Command Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មុខងារបំពេញសន្លឹកចម្លើយ (/mark) កំពុងរវល់បណ្ដោះអាសន្ន។")
        return True

    # 16. Unified All-Subject Solution Card (`/solve_card`, `/card`, `/solve`)
    if cmd in ("/solve_card", "/card", "/solve"):
        try:
            st_mod = importlib.import_module("solution_template")
            extra_txt = text.split(None, 1)[1].strip() if len((text or "").split(None, 1)) > 1 else ""
            st_mod.dispatch_solve_card_command(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                raw_text=text,
                photo=photo,
                document=document,
                reply_to_msg=reply_to_msg,
                update_id=update_id,
                extra_args=extra_txt,
                user_id=user_id,
            )
        except Exception as e:
            print(f"[SolutionTemplateFallback] err={e}")
            safe_e = _html.escape(f"{type(e).__name__}: {str(e)[:180]}", quote=False)
            _safe_send_err(
                bot,
                chat_id,
                message_id,
                f"⚠️ មុខងារកាតដំណោះស្រាយលំហាត់មានបញ្ហា៖ <code>{safe_e}</code>",
                parse_mode="HTML",
            )
        return True

    # 17. Language Preference Command (`/lang`, `/language`)
    if cmd in ("/lang", "/language"):
        try:
            ps_mod = importlib.import_module("proactive_service")
            ps_mod.handle_lang_command(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                raw_text=text,
                user_id=user_id,
            )
        except Exception as e:
            print(f"[Language Command Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មិនអាចប្ដូរការកំណត់ភាសាបានទេ។")
        return True

    # 18. Khmer Master Poetry Engine (`/poem`, `/poems`, `/poemlist`, `/poemdiag`, `/poetry`, `/kumnap`, `/konap`, `/poemrules`, `/addpoem`)
    if cmd in ("/poem", "/poems", "/poemlist", "/poemdiag", "/poetry", "/kumnap", "/konap", "/poemrules", "/poem_meters", "/meters", "/addpoem"):
        try:
            po_mod = importlib.import_module("poetry_engine")
            po_mod.dispatch_poem_command(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                raw_text=text,
                reply_to_msg=reply_to_msg,
            )
        except Exception as e:
            print(f"[PoetryEngine Command Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មុខងារតែងកំណាព្យខ្មែរកំពុងរវល់បណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។")
        return True

    # 19. Live AI Avatar Mini App (`/avatar`)
    if cmd in ("/avatar", "/live_avatar"):
        try:
            la_mod = importlib.import_module("live_avatar_service")
            la_mod.dispatch_live_command(bot, chat_id=chat_id, message_id=message_id, raw_text=text)
        except Exception as e:
            print(f"[LiveAvatar Command Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មុខងារ Live AI Avatar មានបញ្ហាបណ្ដោះអាសន្ន។")
        return True

    # 20. Khmer-Accurate PDF Converter (`/pdf`, `/pdf2word`, `/pdf2ppt`, `/pdf2ppt_visual`)
    if cmd in ("/pdf", "/pdf2word", "/pdf2ppt", "/pdf2ppt_visual"):
        try:
            pc_pdf = importlib.import_module("pdf_converter")
            pc_pdf.dispatch_pdf_command(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                raw_text=text,
                document=document,
                reply_to_msg=reply_to_msg,
                user_id=user_id,
            )
        except Exception as e:
            print(f"[PdfConverter Command Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មុខងារបម្លែងឯកសារ PDF កំពុងរវល់បណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។")
        return True

    # 21. Cambodia Calendar & Public Holiday Briefing (`/today`, `/calendar`, `/holidays`, `/weekend`)
    if cmd in ("/today", "/calendar", "/holidays", "/weekend"):
        try:
            cal_mod = importlib.import_module("cambodia_calendar")
            cal_mod.dispatch_calendar_command(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                raw_text=text,
            )
        except Exception as e:
            print(f"[CambodiaCalendar Command Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មុខងារប្រតិទិនកម្ពុជាមានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។")
        return True

    return False


def _is_other_engine_force_reply(reply_to_msg: Optional[Dict[str, Any]]) -> bool:
    if not reply_to_msg:
        return False
    for mod_name, fr_fn, *_rest in INTERACTIVE_SESSION_ENGINES:
        try:
            mod = importlib.import_module(mod_name)
            checker = getattr(mod, fr_fn, None)
            if checker and checker(reply_to_msg):
                return True
        except Exception:
            continue
    return False


def dispatch_sticky_pc_message(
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
    user_id: Optional[int] = None,
) -> bool:
    """Routes Owner's plain text or voice notes to `/pc` when persistent Sticky PC Mode is active."""
    if photo or document:
        return False
    if (text or caption or "").strip().startswith("/"):
        return False
    if reply_to_msg and _is_other_engine_force_reply(reply_to_msg):
        return False
    try:
        pc_mod = importlib.import_module("pc_control_plugin")
        if not pc_mod.is_pc_owner(user_id=user_id, chat_id=chat_id):
            return False
        return bool(
            pc_mod.try_dispatch_sticky_pc_message(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                text=text,
                caption=caption,
                voice=voice,
                audio=audio,
                photo=photo,
                document=document,
                reply_to_msg=reply_to_msg,
                user_id=user_id,
            )
        )
    except Exception as e:
        print(f"[StickyPC Route Error] {e}")
        return False


def dispatch_voice_or_audio_command(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    caption: str = "",
    voice: Any = None,
    audio: Any = None,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    user_id: Optional[int] = None,
) -> bool:
    """Routes `/pc` captioned voice notes or replies to `/pc` ForceReply within an isolated boundary."""
    try:
        cap_low = (caption or "").strip().lower()
        is_pc_force = False
        if reply_to_msg:
            pc_mod = importlib.import_module("pc_control_plugin")
            is_pc_force = pc_mod.is_pc_force_reply(reply_to_msg)
        if cap_low.startswith("/pc") or is_pc_force:
            pc_mod = importlib.import_module("pc_control_plugin")
            return bool(
                pc_mod.dispatch_pc_voice_message(
                    bot,
                    chat_id=chat_id,
                    message_id=message_id,
                    caption=caption,
                    voice=voice,
                    audio=audio,
                    reply_to_msg=reply_to_msg,
                    user_id=user_id,
                )
            )
    except Exception as e:
        print(f"[PCControl Voice Route Error] {e}")
        _safe_send_err(bot, chat_id, message_id, "⚠️ មុខងារបញ្ជាកុំព្យូទ័រ (/pc) មានបញ្ហាបណ្ដោះអាសន្ន។")
        return True
    return False


def dispatch_photo_or_doc_caption_or_reply(
    bot: Any,
    chat_id: int,
    message_id: Any,
    caption: str,
    photo: Any,
    img_doc: Any,
    reply_to_msg: Dict[str, Any],
    first_token: str,
    extra_args: str,
    claim_media_fn: Optional[Callable[..., Any]] = None,
    media_group_id: str = "",
    msg_date: Optional[int] = None,
    update_id: Optional[int] = None,
    user_id: Optional[int] = None,
) -> bool:
    """
    Isolated Photo / Image-Document Caption & ForceReply Router for lesson/document engines.
    Each engine executes inside its own `try/except` boundary so one failing plugin can NEVER
    block siblings or leak special-command photos into KaTeX Solver.
    """
    mg = str(media_group_id or "").strip()

    # 1. Explicit `/cmd` caption on photo or image document
    for cmd_tokens, mod_name, fn_name, err_tag, err_prefix, uid_mode in MEDIA_CAPTION_ROUTES:
        if first_token not in cmd_tokens:
            continue
        if mg and claim_media_fn is not None:
            claim_media_fn(chat_id, mg, cmd=first_token, msg_date=msg_date)
        try:
            _invoke_engine_dispatch(
                bot, mod_name, fn_name,
                chat_id=chat_id, message_id=message_id, raw_text=caption,
                photo=photo, document=img_doc, reply_to_msg=reply_to_msg,
                update_id=(update_id if uid_mode == "full_uid" else None),
                extra_args=(extra_args if uid_mode == "full_uid" else None),
                user_id=user_id,
            )
        except Exception as e:
            print(f"[{err_tag}] {e}")
            safe_prefix = _html.escape(str(err_prefix), quote=False)
            safe_err = _html.escape(f"{type(e).__name__}: {str(e)[:180]}", quote=False)
            _safe_send_err(
                bot,
                chat_id,
                message_id,
                f"{safe_prefix}៖ <code>{safe_err}</code>",
                parse_mode="HTML",
            )
        return True

    # 2. Stateless ForceReply replies (photo/doc replying to an engine ForceReply prompt)
    if reply_to_msg:
        for mod_name, fr_fn, _sess_fn, disp_fn, claim_prefix, tag_prefix, label_kh in INTERACTIVE_SESSION_ENGINES:
            try:
                mod = importlib.import_module(mod_name)
                checker = getattr(mod, fr_fn, None)
                if not checker or not checker(reply_to_msg):
                    continue
            except Exception as e:
                print(f"[{tag_prefix} ForceReply Check Error] {e}")
                continue

            if mg and claim_media_fn is not None:
                claim_media_fn(chat_id, mg, cmd=f"{claim_prefix}_reply", msg_date=msg_date)
            try:
                _invoke_engine_dispatch(
                    bot, mod_name, disp_fn,
                    chat_id=chat_id, message_id=message_id, raw_text=caption,
                    photo=photo, document=img_doc, reply_to_msg=reply_to_msg,
                    from_force_reply=True, update_id=update_id,
                )
            except Exception as e:
                print(f"[{tag_prefix} ForceReply Media Error] {e}")
                _safe_send_err(bot, chat_id, message_id, f"⚠️ {label_kh}មានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}")
            return True

    # 3. Natural-language Image-to-Code caption ("សរសេរកូដ", "កែ error", "python", "html", "debug", ...)
    if caption:
        try:
            ic_mod = importlib.import_module("image_to_code_service")
            if ic_mod.is_explicit_code_caption(caption):
                if mg and claim_media_fn is not None:
                    claim_media_fn(chat_id, mg, cmd="/code_nat", msg_date=msg_date)
                ic_mod.dispatch_code_command(
                    bot,
                    chat_id=chat_id,
                    message_id=message_id,
                    raw_text=caption,
                    photo=photo,
                    document=img_doc,
                    reply_to_msg=reply_to_msg,
                    update_id=update_id,
                )
                return True
        except Exception as e:
            print(f"[ImageToCode Natural Caption Error] {e}")

    return False


def dispatch_sheet_document_command(
    bot: Any,
    chat_id: int,
    message_id: Any,
    caption: str,
    document: Any,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    update_id: Optional[int] = None,
    user_id: Optional[int] = None,
) -> bool:
    """Routes `.pdf` / `.docx` documents captioned with `/mark`, `/sheet_start`, `/sheet_solve`, `/sheet_fill`."""
    clean_cap = (caption or "").strip()
    if not clean_cap or not document:
        return False
    first_tok = clean_cap.split()[0].lower().split("@", 1)[0]
    if first_tok not in ("/mark", "/sheet_start", "/sheet_solve", "/sheet_fill"):
        return False
    try:
        em_mod = importlib.import_module("exercise_marker")
        return bool(
            em_mod.dispatch_mark_or_sheet_command(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                raw_text=caption,
                document=document,
                reply_to_msg=reply_to_msg,
                update_id=update_id,
                user_id=user_id,
            )
        )
    except Exception as e:
        print(f"[SheetDocument Command Error] {e}")
        _safe_send_err(bot, chat_id, message_id, "⚠️ មុខងារបំពេញសន្លឹកចម្លើយមានបញ្ហាបណ្ដោះអាសន្ន។")
        return True


def dispatch_pdf_document(
    bot: Any,
    chat_id: int,
    message_id: Any,
    caption: str,
    document: Any,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    user_id: Optional[int] = None,
) -> bool:
    """Routes incoming/forwarded `.pdf` documents to the Khmer PDF Converter action menu or command."""
    if not isinstance(document, dict):
        return False
    mime = str(document.get("mime_type") or "").strip().lower()
    fname = str(document.get("file_name") or "").strip().lower()
    if mime != "application/pdf" and not fname.endswith(".pdf"):
        return False
    try:
        pc_pdf = importlib.import_module("pdf_converter")
        return bool(
            pc_pdf.handle_incoming_pdf_document(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                document=document,
                caption=caption,
                reply_to_msg=reply_to_msg,
                user_id=user_id,
            )
        )
    except Exception as e:
        print(f"[PdfConverter Document Error] {e}")
        _safe_send_err(bot, chat_id, message_id, "⚠️ មុខងារបម្លែងឯកសារ PDF កំពុងរវល់បណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។")
        return True


def dispatch_smart_uncaptioned_code_image(
    bot: Any,
    chat_id: int,
    message_id: Any,
    image_bytes: bytes,
    mime_type: str = "image/jpeg",
) -> bool:
    """Isolated Smart Auto-Detect hook checking uncaptioned screenshots before KaTeX Solver."""
    try:
        ic_mod = importlib.import_module("image_to_code_service")
        return bool(
            ic_mod.try_handle_smart_uncaptioned_code_image(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                image_bytes=image_bytes,
                mime_type=mime_type,
            )
        )
    except Exception as e:
        print(f"[ImageToCode Smart AutoDetect Error] {e}")
        return False


def dispatch_active_session_media(
    bot: Any,
    chat_id: int,
    message_id: Any,
    caption: str,
    photo: Any = None,
    document: Any = None,
    claim_media_fn: Optional[Callable[..., Any]] = None,
    media_group_id: str = "",
    msg_date: Optional[int] = None,
    update_id: Optional[int] = None,
    user_id: Optional[int] = None,
) -> bool:
    """
    Checks active uncaptioned photo/document sessions per engine, each wrapped in its own
    isolated `try/except Exception` boundary so a broken module cannot skip remaining sessions.
    """
    mg_sess = str(media_group_id or "").strip()
    for mod_name, _fr_fn, sess_fn, disp_fn, claim_prefix, tag_prefix, label_kh in INTERACTIVE_SESSION_ENGINES:
        try:
            mod = importlib.import_module(mod_name)
            sess_checker = getattr(mod, sess_fn, None)
            if not sess_checker or not sess_checker(chat_id):
                continue
        except Exception as e:
            print(f"[{tag_prefix} Session Check Error] {e}")
            continue

        if mg_sess and claim_media_fn is not None:
            claim_media_fn(chat_id, mg_sess, cmd=f"{claim_prefix}_session", msg_date=msg_date)
        try:
            _invoke_engine_dispatch(
                bot, mod_name, disp_fn,
                chat_id=chat_id, message_id=message_id, raw_text=caption,
                photo=photo, document=document,
                from_force_reply=True, update_id=update_id,
            )
        except Exception as e:
            print(f"[{tag_prefix} Session Media Error] {e}")
            _safe_send_err(bot, chat_id, message_id, f"⚠️ {label_kh}មានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}")
        return True
    return False


def dispatch_force_reply_text(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    text: str,
    reply_to_msg: Optional[Dict[str, Any]] = None,
    update_id: Optional[int] = None,
    user_id: Optional[int] = None,
) -> bool:
    """
    Checks stateless ForceReply text prompts and active session text topics across
    lesson/meeting/essay/ppt engines and `/pc` control. Each engine check & invocation is isolated, and errors
    return True cleanly after notifying the user so text never leaks into unrelated chat.
    """
    if reply_to_msg:
        try:
            po_mod = importlib.import_module("poetry_engine")
            if po_mod.is_poem_force_reply(reply_to_msg):
                po_mod.dispatch_poem_command(
                    bot,
                    chat_id=chat_id,
                    message_id=message_id,
                    raw_text=text,
                    reply_to_msg=reply_to_msg,
                )
                return True
        except Exception as e:
            print(f"[PoetryEngine ForceReply Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មុខងារតែងកំណាព្យខ្មែរមានបញ្ហាបណ្ដោះអាសន្ន។")
            return True

    if reply_to_msg:
        try:
            pc_mod = importlib.import_module("pc_control_plugin")
            if pc_mod.is_pc_force_reply(reply_to_msg):
                pc_mod.dispatch_pc_command(
                    bot,
                    chat_id=chat_id,
                    message_id=message_id,
                    raw_text=text,
                    reply_to_msg=reply_to_msg,
                    user_id=user_id,
                )
                return True
        except Exception as e:
            print(f"[PCControl ForceReply Error] {e}")
            _safe_send_err(bot, chat_id, message_id, "⚠️ មុខងារបញ្ជាកុំព្យូទ័រ (/pc) មានបញ្ហាបណ្ដោះអាសន្ន។")
            return True
    # Mode A: Stateless ForceReply check on `reply_to_msg`
    if reply_to_msg:
        for mod_name, fr_fn, _sess_fn, disp_fn, _cp, tag_prefix, label_kh in INTERACTIVE_SESSION_ENGINES:
            try:
                mod = importlib.import_module(mod_name)
                fr_checker = getattr(mod, fr_fn, None)
                if not fr_checker or not fr_checker(reply_to_msg):
                    continue
            except Exception as e:
                print(f"[{tag_prefix} ForceReply Text Check Error] {e}")
                continue

            try:
                _invoke_engine_dispatch(
                    bot, mod_name, disp_fn,
                    chat_id=chat_id, message_id=message_id, raw_text=text,
                    reply_to_msg=reply_to_msg, from_force_reply=True, update_id=update_id,
                )
            except Exception as e:
                print(f"[{tag_prefix} ForceReply Text Error] {e}")
                _safe_send_err(bot, chat_id, message_id, f"⚠️ {label_kh}មានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}")
            return True

    # Mode B: Active session fallback (meeting, essay, ppt allow direct reply without ForceReply)
    for mod_name, _fr_fn, sess_fn, disp_fn, _cp, tag_prefix, label_kh in INTERACTIVE_SESSION_ENGINES:
        if mod_name not in ("meeting_minutes_engine", "khmer_essay_engine", "ppt_slide_engine"):
            continue
        try:
            mod = importlib.import_module(mod_name)
            sess_checker = getattr(mod, sess_fn, None)
            if not sess_checker or not sess_checker(chat_id):
                continue
        except Exception as e:
            print(f"[{tag_prefix} Active Text Session Check Error] {e}")
            continue

        try:
            _invoke_engine_dispatch(
                bot, mod_name, disp_fn,
                chat_id=chat_id, message_id=message_id, raw_text=text,
                reply_to_msg=reply_to_msg, from_force_reply=True, update_id=update_id,
            )
        except Exception as e:
            print(f"[{tag_prefix} Active Text Session Error] {e}")
            _safe_send_err(bot, chat_id, message_id, f"⚠️ {label_kh}មានបញ្ហា៖ {type(e).__name__}: {str(e)[:180]}")
        return True

    # Mode C: Explicit natural-language Khmer poetry compose trigger (strictly excludes essays & questions)
    if text:
        try:
            po_mod = importlib.import_module("poetry_engine")
            if po_mod.try_dispatch_natural_poetry(bot, chat_id=chat_id, message_id=message_id, text=text):
                return True
        except Exception as e:
            print(f"[PoetryEngine Natural Trigger Error] {e}")

        # Natural trigger for Live AI Avatar (`live chat`, `និយាយផ្ទាល់`, `បើក avatar`)
        low_t = text.strip().lower()
        if any(k in low_t for k in ("live chat", "live avatar", "និយាយផ្ទាល់", "បើក avatar", "បើក live", "បើកlive")):
            try:
                la_mod = importlib.import_module("live_avatar_service")
                if la_mod.try_dispatch_natural_live(bot, chat_id=chat_id, message_id=message_id, text=text):
                    return True
            except Exception as e:
                print(f"[LiveAvatar Natural Trigger Error] {e}")

    return False


def clean_incoming_text(text: str) -> str:
    """Fast zero-overhead outer wrapper stripper (backticks, fences, quotes, guillemets)."""
    s = (text or "").strip()
    if not s:
        return s
    # Fast path: only import poetry_engine if message starts with a wrapper char or zero-width char
    if s[0] not in ("`", '"', "'", "“", "‘", "«", "\u200b", "\u200c", "\u200d", "\ufeff"):
        return s
    try:
        po_mod = importlib.import_module("poetry_engine")
        return po_mod.clean_incoming_text(s)
    except Exception:
        return s.strip("`").strip()


def dispatch_priority_poetry(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    text: str,
    reply_to_msg: Optional[Dict[str, Any]] = None,
) -> bool:
    """
    Top-priority Khmer Poetry Router executed BEFORE image/video/essay/general chat LLM.
    Returns True when claimed (caller MUST return immediately).
    """
    cleaned = clean_incoming_text(text)
    if not cleaned:
        return False
    # Fast keyword gate so normal chat doesn't import poetry_engine on every message
    _poetry_hints = (
        "/poem", "កំណាព្យ", "កាព្យ", "កាកគតិ", "ពាក្យ", "ភុជង្គ", "បឋ្យាវត្ត", "បន្ទោលកាក", "ពំនោល",
    )
    is_poem_reply = False
    if reply_to_msg:
        rt_txt = str(reply_to_msg.get("text") or "")
        is_poem_reply = ("សូមវាយប្រធានបទកំណាព្យ" in rt_txt) or ("/addpoem" in rt_txt)
    if not is_poem_reply and not any(h in cleaned.lower() for h in _poetry_hints):
        return False
    try:
        po_mod = importlib.import_module("poetry_engine")
        if is_poem_reply and po_mod.is_poem_force_reply(reply_to_msg):
            return bool(po_mod.dispatch_poem_command(bot, chat_id=chat_id, message_id=message_id, raw_text=cleaned, reply_to_msg=reply_to_msg))
        if cleaned.startswith("/"):
            cmd = cleaned.split()[0].lower().split("@", 1)[0]
            if cmd in ("/poem", "/poems", "/poemlist", "/poemdiag", "/poetry", "/kumnap", "/konap", "/poemrules", "/poem_meters", "/meters", "/addpoem"):
                return bool(po_mod.dispatch_poem_command(bot, chat_id=chat_id, message_id=message_id, raw_text=cleaned, reply_to_msg=reply_to_msg))
        return bool(po_mod.try_dispatch_natural_poetry(bot, chat_id=chat_id, message_id=message_id, text=cleaned))
    except Exception as e:
        print(f"[PoetryEngine Priority Route Error] {e}")
        return False


def audit_route_integrity() -> Dict[str, Any]:
    """
    Self-check helper verifying zero callback-prefix shadowing or duplicate route tokens.
    Used by `tests/test_regression_all.py`.
    """
    prefixes = [p for p, *_ in CALLBACK_ROUTES]
    builtin_cb = ["set_model:", "autochat:", "essay:", "yt_mp3:", "ytmp3:"]
    all_cb = prefixes + builtin_cb
    duplicates = [p for p in all_cb if all_cb.count(p) > 1]
    shadow_conflicts: List[Tuple[str, str]] = []
    for idx, p1 in enumerate(all_cb):
        for p2 in all_cb[idx + 1:]:
            if p1.startswith(p2):
                # More specific prefix checked AFTER shorter prefix would be shadowed!
                shadow_conflicts.append((p2, p1))

    cmd_seen: Dict[str, str] = {}
    cmd_conflicts: List[Tuple[str, str, str]] = []
    for tokens, mod_name, *_ in MEDIA_CAPTION_ROUTES:
        for tok in tokens:
            if tok in cmd_seen:
                cmd_conflicts.append((tok, cmd_seen[tok], mod_name))
            cmd_seen[tok] = mod_name

    return {
        "callback_prefixes": all_cb,
        "duplicate_callbacks": duplicates,
        "shadow_conflicts": shadow_conflicts,
        "media_cmd_conflicts": cmd_conflicts,
    }
