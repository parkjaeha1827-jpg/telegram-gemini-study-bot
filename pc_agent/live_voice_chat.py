"""
pc_agent/live_voice_chat.py - Two-Way Khmer Continuous Live Voice Chat Engine
===============================================================================
Provides:
  - Adaptive Ambient-Noise VAD capture (~0.4s calibration, ~0.3-0.4s pre-roll,
    ~1.3-1.6s silence stop, echo-safe speaker suppression vs headphones barge-in)
  - Khmer/English Vocabulary Glossary (`pc_agent/voice_glossary.txt`)
  - Single-call Gemini Audio JSON parser with 6-10 turn Conversation History &
    `session_state.json` continuation
  - Intent routing: `chat`, `clarify`, `action`, `continue`, `stop`, `end_session`
  - Auto Re-Listen loop with configurable idle timeout (`PC_LIVE_IDLE_TIMEOUT=12`)
  - Optional `Human Live Mode` vs `Fast Mode` milestone narration + Shared Lock
"""

from __future__ import annotations

import base64
import os
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import desktop_agent as _da
import gemini_live_bridge as _glb
import voice_listener as _vl
import voice_speaker as _vs


DEFAULT_GLOSSARY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voice_glossary.txt")
DEFAULT_HISTORY_TURNS = 8
DEFAULT_LIVE_IDLE_TIMEOUT_SEC = 12.0
DEFAULT_SILENCE_TIMEOUT_SEC = 1.1

_END_SESSION_HINTS = (
    "បញ្ចប់ការជជែក",
    "បិទការជជែក",
    "ឈប់ស្ដាប់",
    "ឈប់ស្តាប់",
    "អរគុណហើយ",
    "លាសិនហើយ",
    "end chat",
    "stop listening",
    "bye",
    "goodbye",
)


def _parse_bool_env(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _parse_float_env(name: str, default: float, min_v: float = 0.5, max_v: float = 120.0) -> float:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return max(min_v, min(max_v, float(raw)))
    except Exception:
        return default


def load_voice_glossary(glossary_path: Optional[str] = None, max_terms: int = 60) -> List[str]:
    """Loads Khmer/English vocabulary hints from `pc_agent/voice_glossary.txt`."""
    path = os.path.abspath(glossary_path or DEFAULT_GLOSSARY_PATH)
    if not os.path.isfile(path):
        return []
    terms: List[str] = []
    seen = set()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                clean = line.strip()
                if not clean or clean.startswith("#"):
                    continue
                low = clean.lower()
                if low not in seen:
                    seen.add(low)
                    terms.append(clean)
                    if len(terms) >= max_terms:
                        break
    except Exception:
        return []
    return terms


def trim_conversation_history(
    history: Optional[Sequence[Dict[str, str]]],
    max_turns: int = DEFAULT_HISTORY_TURNS,
) -> List[Dict[str, str]]:
    """Keeps the most recent `max_turns` (6-10) user/AI turns cleanly."""
    cap = max(1, min(12, int(max_turns or DEFAULT_HISTORY_TURNS)))
    items = [
        {"user": str(t.get("user") or "").strip(), "assistant": str(t.get("assistant") or "").strip()}
        for t in (history or [])
        if isinstance(t, dict) and (t.get("user") or t.get("assistant"))
    ]
    return items[-cap:]


def format_history_for_prompt(history: Optional[Sequence[Dict[str, str]]]) -> str:
    trimmed = trim_conversation_history(history)
    if not trimmed:
        return ""
    lines = ["ប្រវត្តិការសន្ទនាថ្មីៗ (Conversation History)៖"]
    for idx, turn in enumerate(trimmed, start=1):
        if turn["user"]:
            lines.append(f"  ជុំ {idx} អ្នកប្រើ៖ {turn['user']}")
        if turn["assistant"]:
            lines.append(f"  ជុំ {idx} AI៖ {turn['assistant']}")
    return "\n".join(lines)


def parse_live_chat_audio_turn(
    wav_bytes: bytes,
    history: Optional[Sequence[Dict[str, str]]] = None,
    session_state: Optional[Dict[str, Any]] = None,
    glossary_terms: Optional[Sequence[str]] = None,
    execution_mode: str = "human",
    api_key: Optional[str] = None,
    vision_model: Optional[str] = None,
    installed_apps: Optional[Sequence[str]] = None,
) -> Tuple[bool, Dict[str, Any], str]:
    """
    Sends 16kHz mono WAV (`audio/wav`) + conversation history + `session_state.json` +
    real Windows Installed Apps + `voice_glossary.txt` directly to Gemini (`AQ.` + `AIza` rotation)
    at `temperature=0.0` in ONE API call. Returns `(ok, normalized_turn_dict, error_kh)`.
    """
    if not wav_bytes:
        return False, {}, "គ្មានទិន្នន័យសំឡេង"

    terms = list(glossary_terms) if glossary_terms is not None else load_voice_glossary()
    hist_txt = format_history_for_prompt(history)
    sess_txt = _da.format_session_context_for_prompt(session_state)
    pref_mode = "fast" if str(execution_mode or "").strip().lower() == "fast" else "human"
    glossary_line = ", ".join(terms[:50]) if terms else "Word, Excel, PowerPoint, Chrome, Telegram"
    grounding_hints = _da._build_stt_grounding_hints(installed_apps=installed_apps)

    sys_prompt = (
        "អ្នកគឺជាជំនួយការ AI ជជែកផ្ទាល់លើអេក្រង់កុំព្យូទ័រ (Two-Way Khmer Live Voice Chat)។\n"
        f"{grounding_hints}\n"
        f"ពាក្យគន្លឹះបន្ថែម (Glossary Hints): {glossary_line}\n\n"
        "ចូរស្ដាប់សំឡេងខ្មែរ/អង់គ្លេសរបស់អ្នកប្រើដោយប្រុងប្រយ័ត្នបំផុត (ហាមស្មានពាក្យផ្ដេសផ្ដាស) រួចឆ្លើយជា JSON តែមួយគត់៖\n"
        "{\n"
        '  "raw_transcript": "<ពាក្យពិតដែលស្ដាប់ឮជាខ្មែរ/អង់គ្លេស>",\n'
        '  "transcript_kh": "<អត្ថបទកែតម្រូវឈ្មោះកម្មវិធីត្រឹមត្រូវ>",\n'
        '  "confidence": "high|medium|low",\n'
        '  "reply_speech_kh": "<ចម្លើយខ្លីធម្មជាតិ 1-2 ប្រយោគសម្រាប់អានឮជាខ្មែរ>",\n'
        '  "intent": "chat|action|clarify|continue|stop|end_session|noise",\n'
        '  "goal": "<គោលដៅការងារជាក់លាក់ បើ intent=action ឬ continue>",\n'
        '  "execution_mode": "{pref_mode}|human|fast",\n'
        '  "risky_hint": false,\n'
        '  "quick_action": "<focus_or_launch_app|close_app|open_url|screenshot|volume_set|volume_up|volume_down|volume_mute|media_play_pause|media_next|system_info ឬ empty>",\n'
        '  "quick_params": {"app_name": "<ឈ្មោះកម្មវិធីពិត បើបើក/បិទកម្មវិធី>"}\n'
        "}\n\n"
        "ច្បាប់វិភាគ intent៖\n"
        "1) រក្សាឈ្មោះមនុស្សឱ្យត្រូវ (ឧ. «អេង ចាន់ថា»)។ បើឮសំឡេងស្រដៀងកម្មវិធីក្នុងបញ្ជីខាងលើ (ឧ. «ទាក់ទាំដ្រាម» ក្នុងបរិបទបើក/ចូលឆាត) ត្រូវកែជាឈ្មោះកម្មវិធីត្រឹមត្រូវ (`Telegram`)។\n"
        "2) ពេលអ្នកប្រើនិយាយឈ្មោះកម្មវិធីច្បាស់លាស់ (PowerPoint, Word, Excel, Chrome, Telegram, Notepad, Calculator, VS Code, CapCut ។ល។) ត្រូវឆ្លើយ `intent: \"action\"`, `quick_action: \"focus_or_launch_app\"`, `quick_params: {\"app_name\": \"<ឈ្មោះកម្មវិធីពេញ>\"}` ភ្លាមៗ — ហាមឆ្លើយ `clarify` ឬទុក `quick_params` ទទេឡើយ!\n"
        "3) `noise`: មានតែសំឡេងរំខាន/ស្ងាត់/ក្អក (`confidence=\"low\"`)។\n"
        "4) បើមានសំឡេងមនុស្សតែស្ដាប់មិនច្បាស់/តិចពេក និងគ្មានឈ្មោះកម្មវិធី (`confidence=\"low\"`) -> ដាក់ `intent=\"clarify\"` ហើយសួរបញ្ជាក់ខ្លីក្នុង `reply_speech_kh` ជំនួសឱ្យការរត់បញ្ជាខុស!\n"
        "5) `end_session`: អ្នកប្រើនិយាយលា ឬបញ្ជាបញ្ចប់ («បញ្ចប់ការជជែក», «ឈប់ស្ដាប់», «អរគុណហើយ», «stop listening»)។\n"
        "6) `stop`: អ្នកប្រើបញ្ជាបញ្ឈប់ការងារកំពុងធ្វើ («បញ្ឈប់», «ឈប់ធ្វើ», «stop», «cancel»)។\n"
        "7) `chat`: សំណួរទូទៅ ជជែកលេង សួរចំណេះដឹង ដោយមិនប៉ះ Mouse/Keyboard (ឆ្លើយក្នុង `reply_speech_kh` ជាខ្មែរធម្មជាតិខ្លីច្បាស់)។\n"
        "8) `clarify`: បញ្ជាការងារស្រពិចស្រពិល ខ្វះឈ្មោះអ្នកទទួល/ឯកសារ ឬមានកម្មវិធីស្រដៀងគ្នាច្រើន -> សួរបញ្ជាក់ខ្លីក្នុង `reply_speech_kh` ដើម្បីរង់ចាំចម្លើយជុំបន្ទាប់។\n"
        "9) `action` ឬ `continue`: បញ្ជាធ្វើការងារលើ PC (បើក/បិទកម្មវិធី, បង្កើតឯកសារ Word/Excel/PowerPoint/ស្លាយ, ផ្ញើសារ, កែការងារមុន) -> "
        "សរសេរការឆ្លើយទទួលខ្លីៗក្នុង `reply_speech_kh` (ឧ. «ចា៎/បាទ កំពុងបើក Telegram ឱ្យអ្នក...») និងបញ្ជាក់ `goal` ឱ្យច្បាស់។\n"
        f"10) Default `execution_mode` គឺ `{pref_mode}` លើកលែងអ្នកប្រើសុំឱ្យធ្វើលឿន (`fast`) ឬធ្វើដូចមនុស្ស (`human`)។"
    )

    prompt_blocks: List[str] = []
    if hist_txt:
        prompt_blocks.append(hist_txt)
    if sess_txt:
        prompt_blocks.append(sess_txt)
    prompt_blocks.append("សូមស្ដាប់ Audio ជុំនេះ ហើយផ្ដល់ JSON តែមួយគត់៖")

    audio_b64 = base64.b64encode(wav_bytes).decode("ascii")
    user_parts = [
        {"inlineData": {"mimeType": "audio/wav", "data": audio_b64}},
        {"text": "\n\n".join(prompt_blocks)},
    ]

    model_chain = _da._get_audio_model_chain(vision_model)
    ok, parsed, err = _da._call_gemini_rest_json(
        system_instruction=sys_prompt,
        user_parts=user_parts,
        required_key=None,
        api_key=api_key,
        vision_model=vision_model,
        max_output_tokens=1024,
        temperature=0.0,
        timeout_sec=(5.0, 20.0),
        model_chain_override=model_chain,
    )
    if not ok or not isinstance(parsed, dict):
        return False, {}, err or "Gemini Live Chat មិនអាចវិភាគសំឡេងបានទេ"

    if not any(k in parsed for k in ("intent", "reply_speech_kh", "transcript_kh", "raw_transcript", "goal")):
        return False, {}, "Gemini Live Chat InvalidJSON"

    raw_tr = str(parsed.get("raw_transcript") or parsed.get("transcript_kh") or parsed.get("heard_text") or "").strip()
    transcript = str(parsed.get("transcript_kh") or parsed.get("heard_text") or raw_tr).strip()
    conf = str(parsed.get("confidence") or "high").strip().lower()
    if conf not in ("high", "medium", "low"):
        conf = "medium"
    reply_kh = str(parsed.get("reply_speech_kh") or "").strip()
    intent = str(parsed.get("intent") or "").strip().lower()
    goal = str(parsed.get("goal") or parsed.get("corrected_goal") or transcript).strip()
    mode = str(parsed.get("execution_mode") or pref_mode).strip().lower()
    if mode not in ("human", "fast"):
        mode = pref_mode
    risky_hint = bool(parsed.get("risky_hint", False))
    quick_action = str(parsed.get("quick_action") or "").strip()
    quick_params = parsed.get("quick_params") if isinstance(parsed.get("quick_params"), dict) else {}

    low_t = transcript.lower()
    if any(h in low_t for h in _END_SESSION_HINTS):
        intent = "end_session"
    elif intent not in ("chat", "action", "clarify", "continue", "stop", "end_session", "noise"):
        if quick_action:
            intent = "action"
        elif reply_kh and not goal:
            intent = "chat"
        elif transcript:
            intent = "action"
        else:
            intent = "noise"

    if intent == "stop" or low_t in ("stop", "cancel", "abort", "បញ្ឈប់", "ឈប់ធ្វើ"):
        intent = "stop"
    elif conf == "low" and intent in ("action", "continue"):
        intent = "clarify"
        if not reply_kh:
            reply_kh = "សំឡេងមិនសូវច្បាស់ — តើអ្នកអាចនិយាយម្ដងទៀតឱ្យច្បាស់បន្តិចបានទេ?"

    norm_res = _da.normalize_voice_app_intent(
        transcript=transcript or raw_tr,
        goal=goal,
        intent=intent,
        quick_action=quick_action,
        quick_params=quick_params,
        reply_speech_kh=reply_kh,
        confidence=conf,
        direct_action_default=False,
    )

    return True, {
        "raw_transcript": raw_tr,
        "transcript_kh": transcript,
        "confidence": conf,
        "reply_speech_kh": norm_res["reply_speech_kh"],
        "intent": norm_res["intent"],
        "goal": norm_res["goal"],
        "execution_mode": mode,
        "risky_hint": risky_hint,
        "quick_action": norm_res["quick_action"],
        "quick_params": norm_res["quick_params"],
        "extracted_app": norm_res["extracted_app"],
        "resolved_app": norm_res["resolved_app"],
    }, ""


class LiveVoiceChatSession:
    """
    Continuous Two-Way Khmer Live Voice Chat controller:
      - Adaptive Ambient-Noise VAD + Pre-roll + Silence-stop
      - Echo-safe speaker suppression (vs `PC_HEADPHONES_MODE=true` barge-in)
      - 6-10 turn Conversation History + `voice_glossary.txt` + `session_state.json`
      - Multi-turn `chat` / `clarify` / `action` / `continue` / `stop` / `end_session`
      - Background worker execution using Shared `EXECUTION_LOCK` + milestone narration
      - Auto Re-Listen loop returning to Standby after `PC_LIVE_IDLE_TIMEOUT` silence
    """

    def __init__(
        self,
        recorder: _vl.LocalMicrophoneRecorder,
        speaker: _vs.VoiceSpeaker,
        widget: Any,
        execute_task_fn: Callable[[Dict[str, Any], Callable[[str], None]], Tuple[str, str]],
        stop_event: Optional[threading.Event] = None,
        parse_turn_fn: Optional[Callable[..., Tuple[bool, Dict[str, Any], str]]] = None,
        on_log: Optional[Callable[[str, str], None]] = None,
        on_state_change: Optional[Callable[[bool], None]] = None,
        on_abort_active_task: Optional[Callable[[], None]] = None,
        glossary_path: Optional[str] = None,
        sounds_enabled: Optional[bool] = None,
    ) -> None:
        self.recorder = recorder
        self.speaker = speaker
        self.widget = widget
        self.execute_task_fn = execute_task_fn
        self.global_stop_event = stop_event or threading.Event()
        self.parse_turn_fn = parse_turn_fn or parse_live_chat_audio_turn
        self._log = on_log or (lambda _m, _l="info": None)
        self._on_state_change = on_state_change
        self._on_abort_active_task = on_abort_active_task
        self._glossary_path = glossary_path
        self._sounds_on = _parse_bool_env("PC_VOICE_SOUNDS", default=True) if sounds_enabled is None else bool(sounds_enabled)

        self.live_enabled = _parse_bool_env("PC_LIVE_CHAT_MODE", default=False)
        self.execution_mode = _da.get_execution_mode() if hasattr(_da, "get_execution_mode") else "human"
        self.idle_timeout_sec = _parse_float_env("PC_LIVE_IDLE_TIMEOUT", DEFAULT_LIVE_IDLE_TIMEOUT_SEC, 3.0, 60.0)
        self.silence_timeout_sec = _parse_float_env("PC_SILENCE_TIMEOUT", DEFAULT_SILENCE_TIMEOUT_SEC, 0.7, 4.0)
        self.headphones_mode = _parse_bool_env("PC_HEADPHONES_MODE", default=False)

        self._active_event = threading.Event()
        self._manual_stop_listen = threading.Event()
        self._cancel_listen = threading.Event()
        self._state_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._history: List[Dict[str, str]] = []
        self._last_user_text = ""
        self._last_ai_text = ""

    @property
    def active(self) -> bool:
        return self._active_event.is_set()

    @property
    def history(self) -> List[Dict[str, str]]:
        return list(self._history)

    def toggle_execution_mode(self) -> str:
        self.execution_mode = "fast" if self.execution_mode == "human" else "human"
        if hasattr(self.widget, "set_execution_mode"):
            try:
                self.widget.set_execution_mode(self.execution_mode)
            except Exception:
                pass
        lbl = "🚶 Human Live Mode" if self.execution_mode == "human" else "⚡ Fast Mode"
        self.widget.set_status("ready" if not self.active else "listening", lbl, auto_hide=(not self.active))
        return self.execution_mode

    def _update_chat_subtitle(
        self,
        status: str,
        user_txt: Optional[str] = None,
        ai_txt: Optional[str] = None,
        auto_hide: bool = False,
    ) -> None:
        if user_txt is not None:
            self._last_user_text = str(user_txt).strip()
        if ai_txt is not None:
            self._last_ai_text = str(ai_txt).strip()
        if hasattr(self.widget, "set_chat_subtitle"):
            try:
                self.widget.set_chat_subtitle(
                    status=status,
                    user_text=self._last_user_text,
                    ai_text=self._last_ai_text,
                    auto_hide=auto_hide,
                )
                return
            except Exception:
                pass
        parts = []
        if self._last_user_text:
            parts.append(f"អ្នក៖ {self._last_user_text}")
        if self._last_ai_text:
            parts.append(f"AI៖ {self._last_ai_text}")
        self.widget.set_status(status, "\n".join(parts), auto_hide=auto_hide)

    def start(self) -> bool:
        with self._state_lock:
            if self._active_event.is_set():
                return True
            if _parse_bool_env("PC_LIVE_API_EXPERIMENTAL", default=False):
                bridge = _glb.ExperimentalGeminiLiveBridge()
                res = bridge.build_ws_endpoint()
                if not res.get("ok"):
                    self._log(f"[LiveChat] Experimental Native Live fallback -> Smart Live Chat ({res.get('reason')})", "info")

            self._history.clear()
            self._last_user_text = ""
            self._last_ai_text = ""
            self._active_event.set()
            self._manual_stop_listen.clear()
            self._cancel_listen.clear()
            if hasattr(self.widget, "set_live_active"):
                try:
                    self.widget.set_live_active(True)
                except Exception:
                    pass
            if self._on_state_change:
                try:
                    self._on_state_change(True)
                except Exception:
                    pass
            self._thread = threading.Thread(target=self._run_session_loop, name="dara_live_voice_chat", daemon=True)
            self._thread.start()
        return True

    def stop(self, reason: str = "បានបិទ Live Chat") -> None:
        was_active = self._active_event.is_set()
        self._active_event.clear()
        self._cancel_listen.set()
        self._manual_stop_listen.set()
        self.speaker.stop_speaking()
        if hasattr(self.widget, "set_live_active"):
            try:
                self.widget.set_live_active(False)
            except Exception:
                pass
        if self._on_state_change and was_active:
            try:
                self._on_state_change(False)
            except Exception:
                pass
        if was_active:
            self.widget.set_status("ready", reason, auto_hide=True)

    def toggle(self) -> bool:
        if self.active:
            self.stop("បានបញ្ចប់ការជជែកផ្ទាល់")
            return False
        return self.start()

    def barge_in_or_stop_capture(self) -> None:
        """Handles hotkey/stop click during Live Chat: cuts AI speech or finishes current utterance."""
        if self.speaker.is_speaking:
            self.speaker.stop_speaking()
        if self.active:
            self._manual_stop_listen.set()

    def _speak_and_wait_safe(self, text: str, barge_in_wait: bool = False) -> None:
        clean = str(text or "").strip()
        if not clean:
            return
        self._update_chat_subtitle("speaking", ai_txt=clean, auto_hide=False)
        if not self.speaker.enabled:
            time.sleep(0.35)
            return
        wait_flag = not (barge_in_wait and self.headphones_mode)
        self.speaker.speak(clean, interrupt=True, wait=wait_flag)

    def _wait_echo_guard(self) -> None:
        while self._active_event.is_set() and not self.global_stop_event.is_set():
            if not _vs.should_suppress_mic_trigger(self.speaker.is_speaking, headphones_mode=self.headphones_mode):
                break
            time.sleep(0.06)
        if self._active_event.is_set() and not self.headphones_mode:
            time.sleep(0.16)

    def handle_parsed_turn(self, parsed: Dict[str, Any]) -> str:
        """
        Executes a single parsed Live Chat turn (`chat`, `clarify`, `action`, `continue`,
        `stop`, `end_session`, `noise`) and returns next loop directive (`continue` | `end`).
        """
        raw_intent = str(parsed.get("intent") or "chat").strip().lower()
        transcript = str(parsed.get("transcript_kh") or parsed.get("raw_transcript") or parsed.get("transcript") or "").strip()
        raw_reply_kh = str(parsed.get("reply_speech_kh") or "").strip()
        raw_goal = str(parsed.get("goal") or transcript).strip()
        raw_qact = str(parsed.get("quick_action") or "").strip()
        raw_qparams = parsed.get("quick_params") if isinstance(parsed.get("quick_params"), dict) else {}

        # Always run deterministic app-intent rescue & parameter unification (protects direct tests too)
        norm = _da.normalize_voice_app_intent(
            transcript=transcript,
            goal=raw_goal,
            intent=raw_intent,
            quick_action=raw_qact,
            quick_params=raw_qparams,
            reply_speech_kh=raw_reply_kh,
            confidence=str(parsed.get("confidence") or "high"),
            direct_action_default=False,
        )
        intent = norm["intent"]
        reply_kh = norm["reply_speech_kh"]
        goal = norm["goal"]
        qact = norm["quick_action"]
        qparams = norm["quick_params"]
        mode = str(parsed.get("execution_mode") or self.execution_mode).strip().lower()
        if mode not in ("human", "fast"):
            mode = self.execution_mode

        self._log(
            f"[VoiceRoute] transcript={transcript!r} intent={intent} quick_action={qact!r} "
            f"extracted_app={norm.get('extracted_app', '')!r} resolved={norm.get('resolved_app', '')!r}",
            "info",
        )

        if intent == "noise" or (not transcript and not reply_kh):
            return "continue"

        if transcript:
            self._last_user_text = transcript

        if intent == "end_session":
            bye = reply_kh or "បាទ សូមអរគុណ! បើត្រូវការជំនួយ សូមចុច F9 ម្ដងទៀត។"
            self._speak_and_wait_safe(bye)
            self._history = trim_conversation_history(self._history + [{"user": transcript, "assistant": bye}])
            return "end"

        if intent == "stop":
            if self._on_abort_active_task:
                try:
                    self._on_abort_active_task()
                except Exception:
                    pass
            self.speaker.stop_speaking()
            ack = reply_kh or "បានបញ្ឈប់ហើយ។"
            self._speak_and_wait_safe(ack)
            self._history = trim_conversation_history(self._history + [{"user": transcript, "assistant": ack}])
            return "continue"

        if intent in ("chat", "clarify"):
            ans = reply_kh or ("សូមបញ្ជាក់បន្ថែមបន្តិចបានទេ?" if intent == "clarify" else "បាទ/ចា៎!")
            self._speak_and_wait_safe(ans)
            self._history = trim_conversation_history(self._history + [{"user": transcript, "assistant": ans}])
            return "continue"

        # Action or Continuation
        ack = reply_kh or f"បាទ កំពុងធ្វើ៖ {goal[:90]}"
        self._update_chat_subtitle("working", user_txt=transcript, ai_txt=ack, auto_hide=False)
        if self.speaker.enabled:
            self.speaker.speak(ack, interrupt=True, wait=False)

        task_obj: Dict[str, Any] = {
            "task_id": f"live_{int(time.time() * 1000)}",
            "source": "local_voice",
            "goal": goal,
            "heard_text": transcript,
            "intent_type": "quick_action" if qact else "desktop_task",
            "quick_action": qact,
            "quick_params": qparams,
            "execution_mode": mode,
        }

        last_narration = {"ts": 0.0, "msg": ""}

        def _on_milestone(msg: str) -> None:
            clean_m = str(msg or "").strip()
            if not clean_m:
                return
            self._update_chat_subtitle("working", ai_txt=clean_m, auto_hide=False)
            if mode == "human" and self.speaker.enabled:
                now = time.monotonic()
                if clean_m != last_narration["msg"] and (now - last_narration["ts"]) >= 4.0:
                    if not self.speaker.is_speaking:
                        last_narration["ts"] = now
                        last_narration["msg"] = clean_m
                        self.speaker.speak(clean_m, interrupt=False, wait=False)

        status, summary = self.execute_task_fn(task_obj, _on_milestone)
        clean_sum = re.sub(r"<[^>]+>", "", str(summary or "")).strip() or (
            "រួចរាល់ហើយ!" if status == "done" else "មិនអាចបញ្ចប់ការងារបានទេ"
        )

        if status == "done":
            _vl.play_sound_chime("done", enabled=self._sounds_on)
        elif status == "aborted":
            _vl.play_sound_chime("stop", enabled=self._sounds_on)
        else:
            _vl.play_sound_chime("error", enabled=self._sounds_on)

        self._speak_and_wait_safe(clean_sum)
        self._history = trim_conversation_history(
            self._history + [{"user": transcript, "assistant": f"{ack} -> {clean_sum[:160]}"}]
        )
        return "continue"

    def _run_session_loop(self) -> None:
        self._log("[LiveChat] Started continuous Khmer Live Voice Chat loop.", "info")
        first_turn = True
        try:
            while self._active_event.is_set() and not self.global_stop_event.is_set():
                self._wait_echo_guard()
                if not self._active_event.is_set() or self.global_stop_event.is_set():
                    break

                self._manual_stop_listen.clear()
                self._cancel_listen.clear()
                self._update_chat_subtitle("listening", ai_txt="🔴 កំពុងស្ដាប់..." if not first_turn else "🔴 សូមនិយាយមក...", auto_hide=False)
                _vl.play_sound_chime("start", enabled=self._sounds_on, async_play=False)

                ok_rec, wav_bytes, stop_reason, err_kh = self.recorder.record_until_silence(
                    manual_stop_event=self._manual_stop_listen,
                    cancel_event=self._cancel_listen,
                    silence_sec_override=self.silence_timeout_sec,
                    ambient_calibration_ms=400,
                    pre_roll_frames=4,
                    idle_no_speech_timeout_sec=self.idle_timeout_sec,
                    suppress_while_fn=lambda: _vs.should_suppress_mic_trigger(
                        self.speaker.is_speaking, headphones_mode=self.headphones_mode
                    ),
                )
                first_turn = False

                if not self._active_event.is_set() or self.global_stop_event.is_set():
                    break

                if not ok_rec:
                    if stop_reason == "cancelled":
                        break
                    _vl.play_sound_chime("error", enabled=self._sounds_on)
                    self.widget.set_status("muted", err_kh or "⚠️ មីក្រូហ្វូនមានបញ្ហា", auto_hide=True)
                    break

                if not wav_bytes or stop_reason in ("idle_timeout", "no_speech"):
                    self.stop("🟢 ស្ងាត់យូរ — ត្រឡប់ទៅ Standby")
                    return

                self._update_chat_subtitle("thinking", ai_txt="🔵 កំពុងគិត...", auto_hide=False)
                glossary = load_voice_glossary(self._glossary_path)
                sess = _da.load_session_state()
                ok_parse, parsed, err_parse = self.parse_turn_fn(
                    wav_bytes=wav_bytes,
                    history=self._history,
                    session_state=sess,
                    glossary_terms=glossary,
                    execution_mode=self.execution_mode,
                )
                if not ok_parse:
                    _vl.play_sound_chime("error", enabled=self._sounds_on)
                    self._update_chat_subtitle("muted", ai_txt=f"⚠️ {err_parse[:150]}", auto_hide=False)
                    time.sleep(1.0)
                    continue

                directive = self.handle_parsed_turn(parsed)
                if directive == "end":
                    self.stop("🟢 បានបញ្ចប់ការជជែកផ្ទាល់")
                    return
        except Exception as exc:
            self._log(f"[LiveChat Error] {type(exc).__name__}: {str(exc)[:180]}", "error")
            self.stop(f"⚠️ Live Chat Error៖ {type(exc).__name__}")
        finally:
            if self._active_event.is_set():
                self.stop("🟢 Standby")
