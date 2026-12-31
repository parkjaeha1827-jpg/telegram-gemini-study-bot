"""
Vercel Serverless Function Entrypoint (Cold-Start & Region Optimized)
File: api/index.py
Handles GET (health, /live, /api/live-token, /api/preview/<id>, /solution)
and POST (Telegram webhook, /api/live-token, /api/chat-stream SSE).

Performance architecture:
- Zero heavy static imports at module load time (lazy PEP 562 dynamic loading per route).
- Static HTML Mini App & Solution routes emit Cache-Control: public, max-age=3600, stale-while-revalidate=86400.
- Webhook POST delivers Telegram response immediately and flushes non-blocking DB saves post-response.
"""

import os
import sys
import json
import importlib
import urllib.parse
from http.server import BaseHTTPRequestHandler

# Add root directory to sys.path so imports work seamlessly on Vercel
current_dir = os.path.dirname(os.path.abspath(__file__))
parent_dir = os.path.dirname(current_dir)
if parent_dir not in sys.path:
    sys.path.insert(0, parent_dir)

STATIC_HTML_CACHE_HEADER = "public, max-age=3600, stale-while-revalidate=86400"

# Dynamic lazy import map (avoids loading Pillow, Edge-TTS, pytubefix, etc. on unrelated cold-start routes)
_LAZY_EXPORTS = {
    "TelegramBot": "bot_core",
    "decode_solution_payload": "renderer",
    "get_solution_html": "renderer",
    "load_solution_card": "solution_template",
    "render_solution_html": "solution_template",
    "generate_solution_pdf_bytes": "solution_template",
    "verify_solution_request": "solution_template",
    "render_solution_locked_html": "solution_template",
    "PreviewStore": "preview_service",
    "render_preview_not_found_html": "preview_service",
    "create_live_ephemeral_token": "live_service",
    "get_gemini_live_html": "live_service",
    "iter_web_chat_sse_events": "live_service",
    "iter_live_khmer_turn_sse_events": "live_service",
    "process_live_khmer_turn": "live_service",
    "process_live_tts": "live_service",
    "process_live_think": "live_service",
    "get_live_avatar_html": "live_avatar_service",
    "get_default_avatar_image_bytes": "live_avatar_service",
    "handle_live_avatar_diag": "live_avatar_service",
    "handle_live_avatar_probe": "live_avatar_service",
    "handle_live_avatar_reset_cooldown": "live_avatar_service",
    "handle_live_avatar_turn": "live_avatar_service",
    "handle_live_avatar_reply": "live_avatar_service",
    "handle_live_avatar_tts": "live_avatar_service",
    "handle_live_avatar_chat": "live_avatar_service",
    "flush_background_tasks": "gemini_solver",
    "is_authorized_proactive_request": "proactive_service",
    "run_proactive_broadcast": "proactive_service",
    "reset_proactive_slot": "proactive_service",
    "record_proactive_ping": "proactive_service",
    "get_health_check_html": "health_service",
    "analyze_health_metrics_and_advice": "health_service",
    "ocr_lab_sheet_with_gemini": "health_service",
    "get_code_sandbox_html": "code_sandbox_plugin",
    "serve_code_sandbox_raw": "code_sandbox_plugin",
    "handle_pc_api_get": "pc_control_plugin",
    "handle_pc_api_post": "pc_control_plugin",
}


def __getattr__(name: str):
    """PEP 562 dynamic attribute loader: imports target module only when actually accessed."""
    mod_name = _LAZY_EXPORTS.get(name)
    if mod_name:
        mod = importlib.import_module(mod_name)
        val = getattr(mod, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _lazy(name: str):
    """Resolves exported helper via globals() first (preserving unit-test mocks) or dynamic import."""
    if name in globals():
        return globals()[name]
    return __getattr__(name)


class handler(BaseHTTPRequestHandler):
    def _is_route(self, route_name: str, path_prefixes: tuple) -> bool:
        parsed = urllib.parse.urlparse(self.path)
        query_params = urllib.parse.parse_qs(parsed.query)
        if query_params.get("route") == [route_name]:
            return True
        for candidate in (
            parsed.path,
            self.headers.get("x-forwarded-uri", ""),
            self.headers.get("x-matched-path", ""),
        ):
            if not candidate:
                continue
            clean_p = urllib.parse.urlparse(candidate).path.rstrip("/") or "/"
            if clean_p in path_prefixes:
                return True
        return False

    def _serve_live_token(self):
        failed_key = None
        fail_reason = ""
        try:
            content_length = int(self.headers.get("Content-Length", 0) or 0)
            if content_length > 0 and content_length <= 8192:
                raw_body = self.rfile.read(content_length)
                req_json = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                if isinstance(req_json, dict):
                    failed_key = str(req_json.get("failed_key") or "").strip() or None
                    fail_reason = str(req_json.get("reason") or "").strip()[:160]
        except Exception:
            failed_key = None
            fail_reason = ""

        token_fn = _lazy("create_live_ephemeral_token")
        try:
            status_code, payload = token_fn(failed_key=failed_key, fail_reason=fail_reason)
        except TypeError:
            status_code, payload = token_fn()
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def _serve_proactive(self, query_params):
        """Cron endpoint for morning (07:00 ICT), lunch (11:00 ICT), and night (22:00 ICT) daily care."""
        slot_vals = query_params.get("slot") or []
        req_slot = str(slot_vals[0]).strip() if slot_vals and str(slot_vals[0]).strip() else "auto"
        ua = str(self.headers.get("User-Agent") or "").strip()[:120]

        def _log_ping(status_tag: str, detail_str: str = "", slot_name: str = None, extra_data: dict = None) -> None:
            try:
                _lazy("record_proactive_ping")(
                    slot=(slot_name or req_slot),
                    status=status_tag,
                    detail=detail_str,
                    extra={"user_agent": ua, **(extra_data or {})},
                )
            except Exception as e:
                print(f"[Proactive Ping Log Warning] {e}")

        ok_auth, reason = _lazy("is_authorized_proactive_request")(self.headers, query_params)
        if not ok_auth:
            _log_ping("error", f"HTTP 401: {reason}", extra_data={"http_status": 401})
            self.send_response(401)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": False, "error": reason}, ensure_ascii=False).encode("utf-8"))
            return

        reset_vals = query_params.get("reset_slot") or []
        if reset_vals and str(reset_vals[0]).strip():
            result = _lazy("reset_proactive_slot")(str(reset_vals[0]).strip())
            status = 200 if result.get("ok") else 400
            _log_ping(
                "reset" if result.get("ok") else "error",
                (
                    f"reset_slot={reset_vals[0]} (cleared={result.get('cleared_count', 0)})"
                    if result.get("ok")
                    else str(result.get("error") or "reset failed")
                ),
                slot_name=str(result.get("reset_slot") or req_slot),
                extra_data={"http_status": status},
            )
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))
            return

        slot = slot_vals[0] if slot_vals else None
        force_vals = query_params.get("force") or []
        force = bool(force_vals and str(force_vals[0]).lower() in ("1", "true", "yes"))

        try:
            result = _lazy("run_proactive_broadcast")(slot=slot, force=force)
        except Exception as exc:
            _log_ping("error", f"Exception: {exc}", extra_data={"http_status": 500})
            self.send_response(500)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"))
            return

        status = 200 if result.get("ok") else 500
        resolved_slot = str(result.get("slot") or req_slot)
        sent_cnt = int(result.get("sent_count") or 0)
        skipped_cnt = int(result.get("skipped_count") or 0)
        errs = result.get("errors") or []
        if not result.get("ok"):
            ping_status = "error"
            ping_detail = str(result.get("error") or "; ".join(str(e) for e in errs[:2]) or "broadcast failed")
        elif errs and sent_cnt == 0:
            ping_status = "error"
            ping_detail = "; ".join(str(e) for e in errs[:2])
        elif sent_cnt > 0:
            ping_status = "success"
            ping_detail = f"បានផ្ញើ {sent_cnt} នាក់ (រំលង {skipped_cnt})"
        else:
            ping_status = "skipped"
            ping_detail = (
                f"រំលង {skipped_cnt} នាក់ (ផ្ញើរួចហើយថ្ងៃនេះ)"
                if skipped_cnt > 0
                else "មិនមានអ្នកប្រើត្រូវផ្ញើ"
            )

        _log_ping(
            ping_status,
            ping_detail,
            slot_name=resolved_slot,
            extra_data={
                "http_status": status,
                "sent_count": sent_cnt,
                "skipped_count": skipped_cnt,
            },
        )
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))

    def _serve_chat_stream(self):
        """Real-time UTF-8 Server-Sent Events (SSE) chat endpoint for Web App / Mini App."""
        try:
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length) if content_length > 0 else b"{}"
            req = json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            req = {}

        prompt = str(req.get("prompt") or req.get("message") or "").strip()
        chat_id = req.get("chat_id")
        if not prompt:
            self.send_response(400)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": False, "error": "Missing prompt"}, ensure_ascii=False).encode("utf-8"))
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        for sse_bytes in _lazy("iter_web_chat_sse_events")(prompt, chat_id=chat_id):
            self.wfile.write(sse_bytes)
            try:
                self.wfile.flush()
            except Exception:
                pass

    def _serve_health_analyze(self):
        """Fast WHO biometrics & Gemini lifestyle advice JSON endpoint (/api/health-analyze)."""
        try:
            content_length = int(self.headers.get("Content-Length", 0) or 0)
            body = self.rfile.read(content_length) if (0 < content_length <= 32768) else b"{}"
            req = json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            req = {}

        try:
            result = _lazy("analyze_health_metrics_and_advice")(req)
        except Exception as exc:
            result = {
                "ok": False,
                "who_items": [],
                "local_advice": "មានបញ្ហាបណ្ដោះអាសន្ន — សូមពិនិត្យតម្លៃ WHO ខាងលើ។",
                "ai_advice": "",
                "model_used": "",
                "error": str(exc)[:160],
            }

        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))

    def _serve_health_ocr(self):
        """Lab sheet photo OCR endpoint (/api/health-ocr) returning strict extracted JSON fields."""
        try:
            content_length = int(self.headers.get("Content-Length", 0) or 0)
            body = self.rfile.read(content_length) if (0 < content_length <= 3145728) else b"{}"
            req = json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            req = {}

        try:
            result = _lazy("ocr_lab_sheet_with_gemini")(
                image_base64=str(req.get("image_base64") or ""),
                mime_type=str(req.get("mime_type") or "image/jpeg"),
            )
        except Exception as exc:
            result = {
                "ok": False,
                "error": f"{type(exc).__name__}: {str(exc)[:140]}",
                "fields": {},
                "extracted_count": 0,
            }

        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))

    def _check_live_access(self, query_params=None, is_html: bool = False) -> bool:
        """Enforces `access_control.authorize_live_request` on `/live` and `/api/live-*` endpoints."""
        try:
            import access_control as _ac_mod
            ok_acc, reason, _uid = _ac_mod.authorize_live_request(self.headers, query_params or {})
        except Exception as _ae:
            print(f"[LiveAccess Gate Error] {type(_ae).__name__}", flush=True)
            ok_acc, reason = False, "gate_error"
        if ok_acc:
            return True
        if is_html:
            locked_html = (
                "<!DOCTYPE html><html lang='km'><head><meta charset='UTF-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>Live Chat Locked</title></head>"
                "<body style='background:#060812;color:#f3f6ff;font-family:sans-serif;"
                "display:flex;align-items:center;justify-content:center;min-height:100vh;padding:20px;text-align:center;'>"
                "<div style='max-width:360px;background:#111833;padding:24px;border-radius:16px;border:1px solid #334155;'>"
                "<h2 style='margin:0 0 10px;'>🔒 មុខងារ Live Chat ត្រូវបានចាក់សោ</h2>"
                "<p style='color:#cbd5e1;font-size:14px;line-height:1.6;'>សូមវាយ <code>/unlock &lt;លេខកូដ&gt;</code> "
                "ក្នុង Telegram Bot រួចរង់ចាំម្ចាស់ Bot យល់ព្រម ទើបអាចបើក <code>/live</code> បាន។</p>"
                "</div></body></html>"
            )
            self.send_response(403)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(locked_html.encode("utf-8"))
        else:
            self.send_response(403)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(json.dumps({
                "ok": False,
                "error": "⛔ មុខងារ Live Chat ត្រូវបានចាក់សោ — សូមវាយ /unlock ក្នុង Bot រួចរង់ចាំម្ចាស់យល់ព្រម។",
                "reason": reason,
            }, ensure_ascii=False).encode("utf-8"))
        return False

    def _serve_live_khmer_turn(self, query_params=None):
        """Khmer HD Accurate Voice Turn endpoint (/api/live-khmer-turn)."""
        if not self._check_live_access(query_params, is_html=False):
            return
        try:
            content_length = int(self.headers.get("Content-Length", 0) or 0)
            body = self.rfile.read(content_length) if (0 < content_length <= 10485760) else b"{}"
            req = json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            req = {}

        req_dict = req if isinstance(req, dict) else {}
        if req_dict.get("stream") is True:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, no-transform")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            try:
                for sse_bytes in _lazy("iter_live_khmer_turn_sse_events")(req_dict):
                    self.wfile.write(sse_bytes)
                    try:
                        self.wfile.flush()
                    except Exception:
                        pass
            except Exception as exc:
                err_evt = json.dumps({
                    "type": "error",
                    "ok": False,
                    "reply_khmer": "មានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។",
                    "error": f"{type(exc).__name__}: {str(exc)[:140]}",
                }, ensure_ascii=False)
                self.wfile.write(f"data: {err_evt}\n\n".encode("utf-8"))
            return

        try:
            status_code, result = _lazy("process_live_khmer_turn")(req_dict)
        except Exception as exc:
            status_code = 500
            result = {
                "ok": False,
                "heard_khmer": "",
                "reply_khmer": "មានបញ្ហាបណ្ដោះអាសន្ន សូមព្យាយាមម្ដងទៀត។",
                "audio_base64": "",
                "audio_mime": "",
                "error": f"{type(exc).__name__}: {str(exc)[:140]}",
            }

        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))

    def _serve_pc_get(self, route_name: str, parsed, query_params):
        try:
            status_code, payload = _lazy("handle_pc_api_get")(
                route_name=route_name,
                headers=self.headers,
                path=parsed.path,
                query_params=query_params,
            )
        except Exception as exc:
            status_code = 500
            payload = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def _serve_pc_post(self, route_name: str, parsed):
        try:
            content_length = int(self.headers.get("Content-Length", 0) or 0)
            raw_body = self.rfile.read(content_length) if (0 < content_length <= 2097152) else b""
            status_code, payload = _lazy("handle_pc_api_post")(
                route_name=route_name,
                headers=self.headers,
                path=parsed.path,
                raw_body=raw_body,
            )
        except Exception as exc:
            status_code = 500
            payload = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def _serve_live_tts(self, query_params=None):
        """Fast lightweight Khmer TTS endpoint (/api/live-tts) for 2-step async playback."""
        if not self._check_live_access(query_params, is_html=False):
            return
        try:
            content_length = int(self.headers.get("Content-Length", 0) or 0)
            body = self.rfile.read(content_length) if (0 < content_length <= 1048576) else b"{}"
            req = json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            req = {}

        try:
            status_code, result = _lazy("process_live_tts")(req if isinstance(req, dict) else {})
        except Exception as exc:
            status_code = 500
            result = {"ok": False, "audio_base64": "", "audio_mime": "", "error": f"{type(exc).__name__}: {str(exc)[:100]}"}

        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))

    def _serve_live_avatar_image(self, query_params):
        """Serves default front-facing Male/Female human portraits (/api/live/avatar-image?gender=male|female)."""
        gender = ((query_params.get("gender") or ["female"])[0] or "female").strip().lower()
        img_bytes, mime = _lazy("get_default_avatar_image_bytes")(gender)
        if not img_bytes:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(img_bytes)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        self.wfile.write(img_bytes)

    def _serve_live_avatar_probe(self):
        """Protected Live AI multi-provider probe endpoint (/api/live/probe) — zero secret leak."""
        remote_host = ""
        try:
            if getattr(self, "client_address", None):
                remote_host = str(self.client_address[0] or "")
        except Exception:
            remote_host = ""
        try:
            status_code, result = _lazy("handle_live_avatar_probe")(
                headers=self.headers,
                remote_host=remote_host,
            )
        except Exception as exc:
            status_code = 500
            result = {"ok": False, "error": f"{type(exc).__name__}"}

        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))

    def _serve_live_avatar_reset_cooldown(self):
        """Protected Live AI cooldown reset endpoint (/api/live/reset-cooldown)."""
        remote_host = ""
        try:
            if getattr(self, "client_address", None):
                remote_host = str(self.client_address[0] or "")
        except Exception:
            remote_host = ""
        try:
            status_code, result = _lazy("handle_live_avatar_reset_cooldown")(
                headers=self.headers,
                remote_host=remote_host,
            )
        except Exception as exc:
            status_code = 500
            result = {"ok": False, "error": f"{type(exc).__name__}"}

        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))

    def _serve_live_avatar_diag(self):
        """Protected safe Live AI Call diagnostic endpoint (/api/live/diag) — zero secret leak."""
        remote_host = ""
        try:
            if getattr(self, "client_address", None):
                remote_host = str(self.client_address[0] or "")
        except Exception:
            remote_host = ""
        try:
            status_code, result = _lazy("handle_live_avatar_diag")(
                headers=self.headers,
                remote_host=remote_host,
            )
        except Exception as exc:
            status_code = 500
            result = {"ok": False, "error": f"{type(exc).__name__}"}

        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))

    def _serve_live_avatar_turn(self):
        """Single combined anti-stutter Live AI Call turn endpoint (/api/live/turn) with strict initData HMAC auth."""
        max_http_bytes = 6 * 1024 * 1024
        try:
            content_length = int(self.headers.get("Content-Length", 0) or 0)
        except Exception:
            content_length = 0
        if content_length > max_http_bytes:
            self.send_response(413)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": False, "error": "Payload too large"}, ensure_ascii=False).encode("utf-8"))
            return

        raw_body = self.rfile.read(content_length) if content_length > 0 else b""
        content_type = str(self.headers.get("Content-Type") or "application/json")
        remote_host = ""
        try:
            if getattr(self, "client_address", None):
                remote_host = str(self.client_address[0] or "")
        except Exception:
            remote_host = ""

        try:
            status_code, result = _lazy("handle_live_avatar_turn")(
                headers=self.headers,
                raw_body=raw_body,
                content_type=content_type,
                remote_host=remote_host,
            )
        except Exception as exc:
            status_code = 500
            result = {"ok": False, "error": f"{type(exc).__name__}"}

        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))

    def _serve_live_avatar_reply(self):
        """Fast Step-1 Live AI Avatar reply endpoint (/api/live/reply) with strict initData HMAC auth."""
        max_http_bytes = 5 * 1024 * 1024
        try:
            content_length = int(self.headers.get("Content-Length", 0) or 0)
        except Exception:
            content_length = 0
        if content_length > max_http_bytes:
            self.send_response(413)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": False, "error": "Payload too large"}, ensure_ascii=False).encode("utf-8"))
            return

        raw_body = self.rfile.read(content_length) if content_length > 0 else b""
        content_type = str(self.headers.get("Content-Type") or "application/json")
        remote_host = ""
        try:
            if getattr(self, "client_address", None):
                remote_host = str(self.client_address[0] or "")
        except Exception:
            remote_host = ""

        try:
            status_code, result = _lazy("handle_live_avatar_reply")(
                headers=self.headers,
                raw_body=raw_body,
                content_type=content_type,
                remote_host=remote_host,
            )
        except Exception as exc:
            status_code = 500
            result = {"ok": False, "error": f"{type(exc).__name__}"}

        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))

    def _serve_live_avatar_tts(self):
        """Fast Step-2 Sentence-Pipelined TTS endpoint (/api/live/tts) with strict initData HMAC auth."""
        max_http_bytes = 64 * 1024
        try:
            content_length = int(self.headers.get("Content-Length", 0) or 0)
        except Exception:
            content_length = 0
        if content_length > max_http_bytes:
            self.send_response(413)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": False, "error": "Payload too large"}, ensure_ascii=False).encode("utf-8"))
            return

        raw_body = self.rfile.read(content_length) if content_length > 0 else b""
        content_type = str(self.headers.get("Content-Type") or "application/json")
        remote_host = ""
        try:
            if getattr(self, "client_address", None):
                remote_host = str(self.client_address[0] or "")
        except Exception:
            remote_host = ""

        try:
            status_code, result = _lazy("handle_live_avatar_tts")(
                headers=self.headers,
                raw_body=raw_body,
                content_type=content_type,
                remote_host=remote_host,
            )
        except Exception as exc:
            status_code = 500
            result = {"ok": False, "error": f"{type(exc).__name__}"}

        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))

    def _serve_live_chat(self):
        """Live AI Avatar Voice & Text Chat endpoint (/api/live/chat) with strict initData HMAC auth."""
        max_http_bytes = 5 * 1024 * 1024
        try:
            content_length = int(self.headers.get("Content-Length", 0) or 0)
        except Exception:
            content_length = 0
        if content_length > max_http_bytes:
            self.send_response(413)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": False, "error": "Payload too large"}, ensure_ascii=False).encode("utf-8"))
            return

        raw_body = self.rfile.read(content_length) if content_length > 0 else b""
        content_type = str(self.headers.get("Content-Type") or "application/json")
        remote_host = ""
        try:
            if getattr(self, "client_address", None):
                remote_host = str(self.client_address[0] or "")
        except Exception:
            remote_host = ""

        try:
            status_code, result = _lazy("handle_live_avatar_chat")(
                headers=self.headers,
                raw_body=raw_body,
                content_type=content_type,
                remote_host=remote_host,
            )
        except Exception as exc:
            status_code = 500
            result = {"ok": False, "error": f"{type(exc).__name__}"}

        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))

    def _serve_live_think(self, query_params=None):
        """Adaptive deep reasoning & AST-safe math verification endpoint (/api/live/think)."""
        if not self._check_live_access(query_params, is_html=False):
            return
        try:
            content_length = int(self.headers.get("Content-Length", 0) or 0)
            body = self.rfile.read(content_length) if (0 < content_length <= 65536) else b"{}"
            req = json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            req = {}

        try:
            status_code, result = _lazy("process_live_think")(req if isinstance(req, dict) else {})
        except Exception as exc:
            status_code = 500
            result = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:100]}"}

        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))

    def _serve_pc_get(self, route_name: str, parsed, query_params):
        try:
            status_code, payload = _lazy("handle_pc_api_get")(
                route_name=route_name,
                headers=self.headers,
                path=parsed.path,
                query_params=query_params,
            )
        except Exception as exc:
            status_code = 500
            payload = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def _serve_pc_post(self, route_name: str, parsed):
        try:
            content_length = int(self.headers.get("Content-Length", 0) or 0)
            raw_body = self.rfile.read(content_length) if (0 < content_length <= 2097152) else b""
            status_code, payload = _lazy("handle_pc_api_post")(
                route_name=route_name,
                headers=self.headers,
                path=parsed.path,
                raw_body=raw_body,
            )
        except Exception as exc:
            status_code = 500
            payload = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def do_GET(self):
        """Health check endpoint, Gemini Live Mini App (/live), /api/live-token, Live Preview, and KaTeX renderer."""
        parsed = urllib.parse.urlparse(self.path)
        query_params = urllib.parse.parse_qs(parsed.query)

        # 1. Handle /api/proactive (Scheduled Daily Care Cron & Manual Slot Trigger)
        if self._is_route("proactive", ("/api/proactive", "/proactive")):
            self._serve_proactive(query_params)
            return

        # 2. Handle /api/live-token & /api/live/token (Ephemeral Token endpoint - lazy loads live_service only)
        if self._is_route("live-token", ("/api/live-token", "/live-token", "/api/live/token")):
            if not self._check_live_access(query_params, is_html=False):
                return
            self._serve_live_token()
            return

        if self._is_route("live-avatar-image", ("/api/live/avatar-image", "/live/avatar-image")):
            self._serve_live_avatar_image(query_params)
            return

        if self._is_route("live-diag", ("/api/live/diag", "/live/diag")):
            self._serve_live_avatar_diag()
            return

        if self._is_route("live-probe", ("/api/live/probe", "/live/probe")):
            self._serve_live_avatar_probe()
            return

        if self._is_route("live-reset-cooldown", ("/api/live/reset-cooldown", "/live/reset-cooldown")):
            self._serve_live_avatar_reset_cooldown()
            return

        if self._is_route("live-turn", ("/api/live/turn", "/live/turn")):
            self._serve_live_avatar_turn()
            return

        if self._is_route("live-reply", ("/api/live/reply", "/live/reply")):
            self._serve_live_avatar_reply()
            return

        if self._is_route("live-avatar-tts", ("/api/live/tts", "/live/tts")):
            self._serve_live_avatar_tts()
            return

        if self._is_route("live-chat", ("/api/live/chat", "/live/chat")):
            self._serve_live_chat()
            return

        if self._is_route("live-think", ("/api/live/think", "/live/think")):
            self._serve_live_think(query_params)
            return

        if self._is_route("live-khmer-turn", ("/api/live-khmer-turn", "/live-khmer-turn")):
            self._serve_live_khmer_turn(query_params)
            return

        if self._is_route("live-tts", ("/api/live-tts", "/live-tts")):
            self._serve_live_tts(query_params)
            return

        if self._is_route("pc-poll", ("/api/pc/poll", "/pc/poll")):
            self._serve_pc_get("pc-poll", parsed, query_params)
            return

        if self._is_route("pc-task-state", ("/api/pc/task_state", "/pc/task_state")):
            self._serve_pc_get("pc-task-state", parsed, query_params)
            return

        # 3. Handle /health-check (PPG Camera Heart Rate & WHO Biometrics Mini App UI)
        if self._is_route("health-check", ("/health-check", "/api/health-check")):
            html_health = _lazy("get_health_check_html")()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", STATIC_HTML_CACHE_HEADER)
            self.end_headers()
            self.wfile.write(html_health.encode("utf-8"))
            return

        # 4. Handle /live (Gemini Live Mini App & Live AI Avatar UI — strictly no-store)
        if self._is_route("live-avatar", ("/live-avatar", "/api/live-avatar")):
            if not self._check_live_access(query_params, is_html=True):
                return
            html_avatar = _lazy("get_live_avatar_html")()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.end_headers()
            self.wfile.write(html_avatar.encode("utf-8"))
            return

        if self._is_route("live", ("/live", "/api/live")):
            if not self._check_live_access(query_params, is_html=True):
                return
            if (query_params.get("mode") or [""])[0].strip().lower() == "avatar":
                html_live = _lazy("get_live_avatar_html")()
            else:
                html_live = _lazy("get_gemini_live_html")()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.end_headers()
            self.wfile.write(html_live.encode("utf-8"))
            return

        # 4b. Handle /code-sandbox (Interactive HTML/CSS/JS/Python Mini App UI — strictly no-store)
        if self._is_route("code-sandbox", ("/code-sandbox", "/api/code-sandbox")):
            html_cs = _lazy("get_code_sandbox_html")()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.end_headers()
            self.wfile.write(html_cs.encode("utf-8"))
            return

        # 4c. Handle /api/code-sandbox/raw (HMAC-signed raw snippet retrieval endpoint)
        if self._is_route("code-sandbox-raw", ("/api/code-sandbox/raw", "/code-sandbox/raw")):
            try:
                status_cs, res_cs = _lazy("serve_code_sandbox_raw")(query_params)
            except Exception as exc:
                status_cs = 500
                res_cs = {"ok": False, "error": f"{type(exc).__name__}"}
            self.send_response(status_cs)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(json.dumps(res_cs, ensure_ascii=False).encode("utf-8"))
            return

        # 3. Handle Telegram Mini App Live Preview route: /api/preview/<id> or /preview/<id>
        preview_id = None
        if query_params.get("route") == ["preview"] and query_params.get("id"):
            preview_id = query_params["id"][0]
        else:
            for candidate_path in (
                parsed.path,
                self.headers.get("x-forwarded-uri", ""),
                self.headers.get("x-matched-path", ""),
            ):
                if not candidate_path:
                    continue
                clean_p = urllib.parse.urlparse(candidate_path).path
                if clean_p.startswith("/api/preview/"):
                    preview_id = clean_p[len("/api/preview/"):].strip("/").split("/")[0]
                    break
                if clean_p.startswith("/preview/"):
                    preview_id = clean_p[len("/preview/"):].strip("/").split("/")[0]
                    break

        if preview_id:
            fid_list = query_params.get("fid", [])
            sig_list = query_params.get("sig", [])
            fid = fid_list[0] if fid_list else None
            sig = sig_list[0] if sig_list else None

            store = _lazy("PreviewStore")()
            html_content = store.get_preview(preview_id, file_id=fid, sig=sig)
            if html_content:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", STATIC_HTML_CACHE_HEADER)
                self.end_headers()
                self.wfile.write(html_content.encode("utf-8"))
                return

            not_found_html = _lazy("render_preview_not_found_html")(preview_id)
            self.send_response(404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(not_found_html.encode("utf-8"))
            return

        # 4. Handle KaTeX solution HTML render route & Single-Source-of-Truth PDF endpoint (`/api/solution/<id>/pdf`)
        is_solution_pdf = (
            query_params.get("route") == ["solution-pdf"]
            or parsed.path.startswith("/api/solution/") and parsed.path.rstrip("/").endswith("/pdf")
        )
        if is_solution_pdf:
            sol_id = (query_params.get("id") or [""])[0].strip().lower()
            if not sol_id:
                for cand_p in (
                    parsed.path,
                    self.headers.get("x-forwarded-uri", ""),
                    self.headers.get("x-matched-path", ""),
                ):
                    clean_sp = urllib.parse.urlparse(cand_p or "").path.strip("/")
                    if clean_sp.startswith("api/solution/") and clean_sp.endswith("/pdf"):
                        sol_id = clean_sp[len("api/solution/"):-len("/pdf")].strip("/").lower()
                        break
            card_data = _lazy("load_solution_card")(sol_id) if sol_id else None
            ok_p, r_p, _up = _lazy("verify_solution_request")(sol_id, self.headers, query_params, card_data=card_data)
            if not ok_p:
                self.send_response(403)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.end_headers()
                self.wfile.write(json.dumps({"ok": False, "error": "locked", "reason": r_p}, ensure_ascii=False).encode("utf-8"))
                return
            if not card_data:
                self.send_response(404)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(b'{"ok":false,"error":"not_found"}')
                return
            pdf_bytes = _lazy("generate_solution_pdf_bytes")(card_data)
            if not pdf_bytes:
                self.send_response(503)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(b'{"ok":false,"error":"pdf_unavailable"}')
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition", f'attachment; filename="solution_{sol_id[:8]}.pdf"')
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(pdf_bytes)
            return

        is_solution = (
            parsed.path in ("/solution", "/api/solution")
            or parsed.path.startswith("/solution")
            or "c" in query_params
            or query_params.get("route") == ["solution"]
            or "solution" in self.headers.get("x-matched-path", "")
            or "solution" in self.headers.get("x-forwarded-uri", "")
        )

        if is_solution:
            # 4A. Unified All-Subject Solution Card route (`/solution/<id>` or `?id=<id>`)
            sol_id = (query_params.get("id") or [""])[0].strip().lower()
            if not sol_id:
                for cand_p in (
                    parsed.path,
                    self.headers.get("x-forwarded-uri", ""),
                    self.headers.get("x-matched-path", ""),
                ):
                    if not cand_p:
                        continue
                    clean_sp = urllib.parse.urlparse(cand_p).path.strip("/")
                    if clean_sp.startswith("solution/"):
                        sol_id = clean_sp[len("solution/"):].split("/")[0].strip().lower()
                        break
            if sol_id:
                card_data = _lazy("load_solution_card")(sol_id)
                ok_sol, r_sol, _u_sol = _lazy("verify_solution_request")(sol_id, self.headers, query_params, card_data=card_data)
                if not ok_sol:
                    self.send_response(403)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                    self.end_headers()
                    self.wfile.write(_lazy("render_solution_locked_html")(r_sol).encode("utf-8"))
                    return
                if card_data:
                    card_html = _lazy("render_solution_html")(card_data, sol_id=sol_id, query_string=parsed.query)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Cache-Control", STATIC_HTML_CACHE_HEADER)
                    self.end_headers()
                    self.wfile.write(card_html.encode("utf-8"))
                    return
                self.send_response(404)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write("<html><meta charset='utf-8'><body><h3>មិនមានកាតដំណោះស្រាយនេះទេ (Solution card expired or not found)</h3></body></html>".encode("utf-8"))
                return

            c_list = query_params.get("c", [])
            payload = c_list[0] if c_list else ""
            markdown_text = _lazy("decode_solution_payload")(payload)
            if not markdown_text:
                markdown_text = "## មិនមានទិន្នន័យដំណោះស្រាយ (No solution content)"

            html_sol = _lazy("get_solution_html")(markdown_text)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", STATIC_HTML_CACHE_HEADER)
            self.end_headers()
            self.wfile.write(html_sol.encode("utf-8"))
            return

        # 5. Default Health check response (ultra-fast: zero heavy module imports!)
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()

        status_data = {
            "status": "online",
            "service": "Telegram Gemini Study Bot",
            "region": "sin1",
            "model": "auto (gemini-2.5-flash / gemini-2.5-pro)",
            "ready": bool(
                os.environ.get("TELEGRAM_BOT_TOKEN")
                and (os.environ.get("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEYS"))
            ),
            "message": "Send POST requests with Telegram update payloads to /api/webhook or /"
        }
        self.wfile.write(json.dumps(status_data, indent=2, ensure_ascii=False).encode("utf-8"))

    def do_POST(self):
        """Processes incoming Telegram Webhook updates, /api/live-token, /api/chat-stream, and /api/proactive."""
        parsed = urllib.parse.urlparse(self.path)
        query_params = urllib.parse.parse_qs(parsed.query)

        if self._is_route("proactive", ("/api/proactive", "/proactive")):
            self._serve_proactive(query_params)
            return

        if self._is_route("live-token", ("/api/live-token", "/live-token", "/api/live/token")):
            if not self._check_live_access(query_params, is_html=False):
                return
            self._serve_live_token()
            return

        if self._is_route("live-avatar-image", ("/api/live/avatar-image", "/live/avatar-image")):
            self._serve_live_avatar_image(query_params)
            return

        if self._is_route("live-diag", ("/api/live/diag", "/live/diag")):
            self._serve_live_avatar_diag()
            return

        if self._is_route("live-probe", ("/api/live/probe", "/live/probe")):
            self._serve_live_avatar_probe()
            return

        if self._is_route("live-reset-cooldown", ("/api/live/reset-cooldown", "/live/reset-cooldown")):
            self._serve_live_avatar_reset_cooldown()
            return

        if self._is_route("live-turn", ("/api/live/turn", "/live/turn")):
            self._serve_live_avatar_turn()
            return

        if self._is_route("live-reply", ("/api/live/reply", "/live/reply")):
            self._serve_live_avatar_reply()
            return

        if self._is_route("live-avatar-tts", ("/api/live/tts", "/live/tts")):
            self._serve_live_avatar_tts()
            return

        if self._is_route("live-chat", ("/api/live/chat", "/live/chat")):
            self._serve_live_chat()
            return

        if self._is_route("live-think", ("/api/live/think", "/live/think")):
            self._serve_live_think(query_params)
            return

        if self._is_route("live-khmer-turn", ("/api/live-khmer-turn", "/live-khmer-turn")):
            self._serve_live_khmer_turn(query_params)
            return

        if self._is_route("live-tts", ("/api/live-tts", "/live-tts")):
            self._serve_live_tts(query_params)
            return

        if self._is_route("pc-poll", ("/api/pc/poll", "/pc/poll")):
            self._serve_pc_get("pc-poll", parsed, query_params)
            return

        if self._is_route("pc-task-state", ("/api/pc/task_state", "/pc/task_state")):
            self._serve_pc_get("pc-task-state", parsed, query_params)
            return

        if self._is_route("chat-stream", ("/api/chat-stream", "/chat-stream")):
            self._serve_chat_stream()
            return

        if self._is_route("health-analyze", ("/api/health-analyze", "/health-analyze")):
            self._serve_health_analyze()
            return

        if self._is_route("health-ocr", ("/api/health-ocr", "/health-ocr")):
            self._serve_health_ocr()
            return

        if self._is_route("pc-result", ("/api/pc/result", "/pc/result")):
            self._serve_pc_post("pc-result", parsed)
            return

        if self._is_route("pc-heartbeat", ("/api/pc/heartbeat", "/pc/heartbeat")):
            self._serve_pc_post("pc-heartbeat", parsed)
            return

        if self._is_route("pc-request-confirm", ("/api/pc/request_confirm", "/pc/request_confirm")):
            self._serve_pc_post("pc-request-confirm", parsed)
            return

        # Check optional webhook secret header for security
        webhook_secret = os.environ.get("WEBHOOK_SECRET")
        if webhook_secret:
            token_header = self.headers.get("X-Telegram-Bot-Api-Secret-Token")
            if token_header != webhook_secret:
                self.send_response(403)
                self.end_headers()
                self.wfile.write(b'{"error": "Unauthorized secret token"}')
                return

        # Read JSON body
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)

        try:
            update = json.loads(body.decode("utf-8"))
            print(f"[WebhookIn] update_id={update.get('update_id')} keys={list(update.keys())}", flush=True)
            bot = _lazy("TelegramBot")()
            bot.handle_update(update)
        except Exception as e:
            print(f"[Webhook Error] {type(e).__name__}: {e}", flush=True)

        # Always return 200 OK immediately so Telegram webhook closes cleanly
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        self.wfile.write(b'{"ok": true}')
        try:
            self.wfile.flush()
        except Exception:
            pass

        # Flush non-blocking DB writes AFTER Telegram reply & webhook 200 OK were already sent
        if "gemini_solver" in sys.modules:
            try:
                _lazy("flush_background_tasks")(timeout=2.5)
            except Exception:
                pass
