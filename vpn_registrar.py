"""
Lightweight Automated VPN Website Account Registrar
---------------------------------------------------
Isolated module for the daily Telegram Bot (`bot_core.py`).
Uses ONLY lightweight HTTP + HTML parsing (`httpx` + `beautifulsoup4`/`html.parser`).
Never uses Playwright, Selenium, or headless Chrome, and never attempts to bypass CAPTCHAs.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import html as _html
import json
import os
import re
import secrets
import string
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import httpx
import requests

try:
    from bs4 import BeautifulSoup  # type: ignore
except Exception:
    BeautifulSoup = None  # type: ignore


_BROWSER_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,km;q=0.8",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}

_VPN_CONFIG_URI_RE = re.compile(
    r"(?:vmess|vless|trojan|ss)://[^\s\"'<>`\\]+",
    re.IGNORECASE,
)

_SERVER_FULL_RE = re.compile(
    r"(?:server\s*(?:is\s*)?full|limit\s*reached|account\s*limit|max(?:imum)?\s*(?:account|user)s?\s*reached|"
    r"daily\s*limit|quota\s*exceeded|out\s*of\s*stock|server\s*penuh|limit\s*habis|full\s*server|"
    r"create\s*limit\s*exceeded|no\s*slots?\s*available)",
    re.IGNORECASE,
)

_USERNAME_TAKEN_RE = re.compile(
    r"(?:username\s*(?:is\s*)?(?:already\s*(?:exists?|taken|used|registered)|taken|exists?)|"
    r"user\s*already\s*exists?|already\s*been\s*taken|duplicate\s*(?:user|username)|"
    r"account\s*already\s*exists?|sudah\s*(?:ada|terdaftar|digunakan))",
    re.IGNORECASE,
)

_SUCCESS_HINT_RE = re.compile(
    r"(?:success(?:fully)?\s*(?:created|registered)|account\s*(?:created|details?|info)|"
    r"berhasil\s*dibuat|created\s*successfully|your\s*(?:ssh|vpn|v2ray|vmess|vless|trojan)\s*account|"
    r"expired?\s*date|active\s*until|uuid\s*:)",
    re.IGNORECASE,
)

_USERNAME_FIELD_HINTS = ("username", "user", "nama", "name", "account", "login", "nick", "id_user")
_PASSWORD_FIELD_HINTS = ("password", "pass", "pwd", "sandi")
_BUG_SNI_FIELD_HINTS = ("bug", "sni", "bug_host", "bughost", "host_bug", "wildcard", "cdn")
_EMAIL_FIELD_HINTS = ("email", "mail")
_IGNORE_FORM_INPUT_HINTS = ("search", "query", "q", "newsletter", "subscribe", "comment")


def generate_random_username(prefix: str = "khvpn", suffix_len: int = 5) -> str:
    """Generates a unique random VPN username such as `khvpn84k2m`."""
    alphabet = string.ascii_lowercase + string.digits
    suffix = "".join(secrets.choice(alphabet) for _ in range(max(4, int(suffix_len))))
    return f"{prefix}{suffix}"


def generate_random_password(length: int = 8) -> str:
    """Generates an 8-character random alphanumeric password."""
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(max(6, int(length))))


def normalize_server_url(raw_url: str) -> Optional[str]:
    """Validates and normalizes a user-supplied VPN server registration URL."""
    u = (raw_url or "").strip().strip("<>()[]")
    if not u:
        return None
    if not re.match(r"^https?://", u, re.IGNORECASE):
        if "." in u and " " not in u:
            u = "https://" + u
        else:
            return None
    parsed = urlparse(u)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or "." not in parsed.netloc:
        return None
    return u


_LOGIN_URL_PATH_RE = re.compile(
    r"(?:^|/)(?:login|signin|sign[-_]?in|log[-_]?in|auth/login|users?/sign[-_]?in|account/login)(?:/|$|\?)",
    re.IGNORECASE,
)

_LOGIN_PAGE_TITLE_RE = re.compile(
    r"<title[^>]*>[^<]*(?:sign\s*in|log\s*in|login|masuk|member\s*area|authentication)[^<]*</title>",
    re.IGNORECASE,
)

_LOGIN_WALL_TEXT_RE = re.compile(
    r"(?:sign\s*in\s*(?:with\s*google|to\s*continue|to\s*your\s*account|required)?|"
    r"log\s*in\s*(?:to\s*continue|to\s*your\s*account|required)|"
    r"please\s*(?:sign\s*in|log\s*in|login)|"
    r"you\s*must\s*(?:be\s*logged\s*in|log\s*in|sign\s*in)|"
    r"don['’]t\s*have\s*an\s*account\?\s*(?:sign\s*up|register)|"
    r"forgot\s*(?:your\s*)?password|"
    r"remember\s*me)",
    re.IGNORECASE,
)

_VPN_CREATE_PAGE_HINT_RE = re.compile(
    r"(?:create\s*(?:ssh|vpn|v2ray|vmess|vless|trojan|account)|"
    r"ssh\s*server|v2ray\s*server|vmess\s*server|vless\s*server|trojan\s*server|"
    r"bug\s*host|sni\s*host|server\s*host|create\s*account)",
    re.IGNORECASE,
)


def detect_login_required(
    initial_url: str,
    effective_url: str,
    html_text: str,
) -> Optional[str]:
    """
    Detects when a VPN website redirects to or displays a Sign In / Login wall
    (e.g. OpenTunnel / member-only panels) so the bot reports clearly instead of failing silently.
    Returns a reason string if Login is required, or None.
    """
    eff_path = urlparse(effective_url or "").path or ""
    init_path = urlparse(initial_url or "").path or ""
    low_html = (html_text or "").lower()

    # 1. Redirected directly to a /login or /signin URL
    if _LOGIN_URL_PATH_RE.search(eff_path) and not _LOGIN_URL_PATH_RE.search(init_path):
        return f"Redirect ទៅផ្ទាំង Sign In / Login ({eff_path})"
    if _LOGIN_URL_PATH_RE.search(eff_path):
        return f"ទំព័រ Sign In / Login ({eff_path})"

    # 2. Login title or Sign-In wall markers without VPN account creation controls
    has_login_title = bool(_LOGIN_PAGE_TITLE_RE.search(html_text or ""))
    has_login_wall = bool(_LOGIN_WALL_TEXT_RE.search(html_text or ""))
    has_vpn_create_hint = bool(_VPN_CREATE_PAGE_HINT_RE.search(html_text or ""))

    if has_login_title and not has_vpn_create_hint:
        return "ផ្ទាំង Sign In / Login"

    if has_login_wall and not has_vpn_create_hint:
        if any(
            k in low_html
            for k in (
                'type="password"',
                "type='password'",
                "accounts.google.com",
                "sign in with google",
                "continue with google",
                "login with telegram",
                "action=\"/login",
                "action='/login",
            )
        ):
            return "ផ្ទាំង Sign In / Login"

    return None


def detect_captcha_or_antibot(
    html_text: str,
    status_code: int = 200,
    headers: Optional[Dict[str, str]] = None,
) -> Optional[str]:
    """
    Detects Cloudflare Challenge / Turnstile, Google reCAPTCHA, hCaptcha, or other CAPTCHA gates.
    Returns a human-readable CAPTCHA type string when blocked, or None if clean.
    """
    low = (html_text or "").lower()
    hdr_low = {str(k).lower(): str(v).lower() for k, v in (headers or {}).items()}

    # 1. Cloudflare Turnstile or JS Challenge
    if (
        "cf-turnstile" in low
        or "challenges.cloudflare.com/turnstile" in low
        or "turnstile/v0/api.js" in low
    ):
        return "Cloudflare Turnstile (cf-turnstile)"
    if (
        "<title>just a moment...</title>" in low
        or "just a moment..." in low
        and ("cloudflare" in low or "cf-browser-verification" in low or "__cf_chl_opt" in low)
    ) or (
        "checking your browser before accessing" in low
        or "cf-challenge-running" in low
        or "__cf_chl_opt" in low
        or (
            status_code in (403, 503)
            and "cloudflare" in hdr_low.get("server", "")
            and ("challenge" in low or "attention required" in low or "ray id" in low)
        )
    ):
        return "Cloudflare Anti-Bot Challenge (Just a moment...)"

    # 2. Google reCAPTCHA
    if (
        "g-recaptcha" in low
        or "google.com/recaptcha" in low
        or "recaptcha.net/recaptcha" in low
        or "grecaptcha.execute" in low
    ):
        return "Google reCAPTCHA (g-recaptcha)"

    # 3. hCaptcha
    if (
        "h-captcha" in low
        or "js.hcaptcha.com" in low
        or "hcaptcha.com/1/api.js" in low
    ):
        return "hCaptcha (h-captcha)"

    # 4. Generic Altcha / Arkose / image captcha input
    if "altcha-widget" in low or "arkoselabs" in low:
        return "Anti-Bot CAPTCHA (Altcha / Arkose)"

    return None


def _html_to_clean_text(html_text: str, max_chars: int = 4000) -> str:
    """Extracts readable text from HTML cleanly and trims to `max_chars`."""
    if not html_text:
        return ""
    if BeautifulSoup is not None:
        try:
            soup = BeautifulSoup(html_text, "html.parser")
            for tag in soup(["script", "style", "noscript", "svg"]):
                tag.decompose()
            text = soup.get_text("\n", strip=True)
        except Exception:
            text = re.sub(r"<[^>]+>", " ", html_text)
    else:
        stripped = re.sub(r"<(script|style|noscript)[^>]*>[\s\S]*?</\1>", " ", html_text, flags=re.IGNORECASE)
        text = re.sub(r"<[^>]+>", "\n", stripped)
    text = _html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    clean = "\n".join(ln for ln in lines if ln)
    if len(clean) > max_chars:
        return clean[:max_chars]
    return clean


def _matches_any_hint(field_descriptor: str, hints: Tuple[str, ...]) -> bool:
    low = (field_descriptor or "").strip().lower()
    if not low:
        return False
    return any(h in low for h in hints)


def parse_vpn_registration_form(html_text: str, base_url: str) -> Optional[Dict[str, Any]]:
    """
    Smart HTML `<form>` parser:
    Locates the VPN registration `<form>` containing a Username/User/Name field,
    collects ALL hidden inputs (`_token`, `csrf_token`, `server_id`, `host`, `port`, etc.),
    default `<select>` options, and identifies username/password/bug-host field names.
    """
    if not html_text:
        return None

    if BeautifulSoup is None:
        return _parse_vpn_form_regex_fallback(html_text, base_url)

    soup = BeautifulSoup(html_text, "html.parser")
    meta_csrf = ""
    meta_tag = soup.find("meta", attrs={"name": re.compile(r"^csrf[-_]?token$", re.IGNORECASE)})
    if meta_tag and meta_tag.get("content"):
        meta_csrf = str(meta_tag.get("content")).strip()

    best_candidate: Optional[Tuple[int, Dict[str, Any]]] = None
    for form in soup.find_all("form"):
        method = str(form.get("method") or "POST").strip().upper()
        if method not in ("GET", "POST"):
            method = "POST"
        action_raw = str(form.get("action") or "").strip()
        action_url = urljoin(base_url, action_raw) if action_raw else base_url

        fields: Dict[str, str] = {}
        username_field: Optional[str] = None
        password_field: Optional[str] = None
        bug_sni_field: Optional[str] = None
        bug_sni_required = False
        email_field: Optional[str] = None
        email_required = False
        has_captcha_input = False
        visible_text_inputs: List[str] = []
        score = 0

        for inp in form.find_all("input"):
            itype = str(inp.get("type") or "text").strip().lower()
            name = str(inp.get("name") or "").strip()
            if not name or itype in ("button", "reset", "file", "image"):
                continue
            val = str(inp.get("value") or "")
            desc = " ".join([
                name,
                str(inp.get("id") or ""),
                str(inp.get("placeholder") or ""),
                str(inp.get("aria-label") or ""),
            ]).lower()
            is_req = inp.has_attr("required")

            if itype == "hidden":
                fields[name] = val
                if any(k in name.lower() for k in ("token", "csrf", "server", "host", "port", "protocol")):
                    score += 2
                continue
            if itype == "submit":
                if val:
                    fields.setdefault(name, val)
                if any(k in (val + " " + desc).lower() for k in ("create", "register", "generate", "submit", "buat")):
                    score += 3
                continue
            if itype == "radio":
                if inp.has_attr("checked") or name not in fields:
                    fields[name] = val or "1"
                continue
            if itype == "checkbox":
                if inp.has_attr("checked") or is_req or any(k in desc for k in ("agree", "term", "accept")):
                    fields[name] = val or "on"
                continue

            if "captcha" in desc or "security_code" in desc:
                has_captcha_input = True

            if itype == "password" or _matches_any_hint(desc, _PASSWORD_FIELD_HINTS):
                if password_field is None:
                    password_field = name
                fields[name] = val
                score += 4
                continue

            if itype == "email" or _matches_any_hint(desc, _EMAIL_FIELD_HINTS):
                if email_field is None:
                    email_field = name
                    email_required = is_req
                fields[name] = val
                continue

            if _matches_any_hint(desc, _BUG_SNI_FIELD_HINTS):
                if bug_sni_field is None:
                    bug_sni_field = name
                    bug_sni_required = is_req
                fields[name] = val
                score += 2
                continue

            if _matches_any_hint(desc, _IGNORE_FORM_INPUT_HINTS):
                score -= 5
                continue

            if itype in ("text", "search", "tel", ""):
                visible_text_inputs.append(name)
                fields[name] = val
                if _matches_any_hint(desc, _USERNAME_FIELD_HINTS):
                    if username_field is None:
                        username_field = name
                    score += 8

        for sel in form.find_all("select"):
            name = str(sel.get("name") or "").strip()
            if not name:
                continue
            selected_opt = sel.find("option", selected=True)
            chosen_val = ""
            if selected_opt is not None:
                chosen_val = str(selected_opt.get("value") if selected_opt.get("value") is not None else selected_opt.get_text(strip=True))
            else:
                for opt in sel.find_all("option"):
                    ov = str(opt.get("value") if opt.get("value") is not None else opt.get_text(strip=True)).strip()
                    if ov:
                        chosen_val = ov
                        break
            fields[name] = chosen_val
            if any(k in name.lower() for k in ("server", "port", "protocol", "network", "tls")):
                score += 2

        for ta in form.find_all("textarea"):
            name = str(ta.get("name") or "").strip()
            if name:
                fields[name] = ta.get_text() or ""

        if username_field is None and visible_text_inputs:
            # Fallback to first text input when form looks like a creation form
            form_txt = form.get_text(" ", strip=True).lower()
            if any(k in form_txt for k in ("create", "username", "ssh", "vmess", "vless", "trojan", "vpn", "account", "buat")):
                username_field = visible_text_inputs[0]
                score += 4

        if username_field is None:
            continue

        if meta_csrf and "_token" not in fields and "csrf_token" not in fields:
            # Keep meta csrf header info separately so we can send X-CSRF-TOKEN safely
            pass

        if method == "POST":
            score += 3
        if any(k in action_url.lower() for k in ("create", "register", "generate", "account", "ssh", "v2ray", "vmess", "vless", "trojan")):
            score += 4

        cand = {
            "method": method,
            "action_url": action_url,
            "fields": fields,
            "username_field": username_field,
            "password_field": password_field,
            "bug_sni_field": bug_sni_field,
            "bug_sni_required": bug_sni_required,
            "email_field": email_field,
            "email_required": email_required,
            "has_captcha_input": has_captcha_input,
            "meta_csrf": meta_csrf,
        }
        if best_candidate is None or score > best_candidate[0]:
            best_candidate = (score, cand)

    return best_candidate[1] if best_candidate is not None else None


def _parse_vpn_form_regex_fallback(html_text: str, base_url: str) -> Optional[Dict[str, Any]]:
    """Minimal fallback form parser when `beautifulsoup4` is unavailable."""
    form_m = re.search(r"<form([^>]*)>([\s\S]*?)</form>", html_text, re.IGNORECASE)
    if not form_m:
        return None
    attrs, body = form_m.group(1), form_m.group(2)
    method_m = re.search(r'method=["\']?([a-zA-Z]+)', attrs, re.IGNORECASE)
    action_m = re.search(r'action=["\']([^"\']*)["\']', attrs, re.IGNORECASE)
    method = (method_m.group(1).upper() if method_m else "POST")
    action_url = urljoin(base_url, action_m.group(1)) if action_m else base_url

    fields: Dict[str, str] = {}
    username_field: Optional[str] = None
    password_field: Optional[str] = None
    bug_sni_field: Optional[str] = None

    for inp_m in re.finditer(r"<input([^>]+)>", body, re.IGNORECASE):
        ia = inp_m.group(1)
        nm_m = re.search(r'name=["\']([^"\']+)["\']', ia, re.IGNORECASE)
        if not nm_m:
            continue
        name = nm_m.group(1).strip()
        tp_m = re.search(r'type=["\']?([a-zA-Z0-9_-]+)', ia, re.IGNORECASE)
        itype = tp_m.group(1).lower() if tp_m else "text"
        val_m = re.search(r'value=["\']([^"\']*)["\']', ia, re.IGNORECASE)
        val = _html.unescape(val_m.group(1)) if val_m else ""
        fields[name] = val
        if itype == "hidden":
            continue
        if itype == "password" or _matches_any_hint(name, _PASSWORD_FIELD_HINTS):
            password_field = password_field or name
        elif _matches_any_hint(name, _BUG_SNI_FIELD_HINTS):
            bug_sni_field = bug_sni_field or name
        elif _matches_any_hint(name, _USERNAME_FIELD_HINTS):
            username_field = username_field or name

    if not username_field:
        return None
    return {
        "method": method if method in ("GET", "POST") else "POST",
        "action_url": action_url,
        "fields": fields,
        "username_field": username_field,
        "password_field": password_field,
        "bug_sni_field": bug_sni_field,
        "bug_sni_required": False,
        "email_field": None,
        "email_required": False,
        "has_captcha_input": "captcha" in body.lower(),
        "meta_csrf": "",
    }


def extract_vpn_configs_and_details(html_text: str, clean_text: str) -> Tuple[List[str], Dict[str, str]]:
    """Extracts direct VPN URIs (`vmess://`, `vless://`, `trojan://`, `ss://`) and account fields via regex."""
    raw_configs: List[str] = []
    for source in (_html.unescape(html_text or ""), clean_text or ""):
        for m in _VPN_CONFIG_URI_RE.findall(source):
            uri = m.strip().rstrip(".,;)]}")
            if len(uri) > 12 and uri not in raw_configs:
                raw_configs.append(uri)

    details: Dict[str, str] = {}
    field_patterns: List[Tuple[str, str]] = [
        ("host", r"(?:host(?:\s*name)?|server(?:\s*host)?|address|domain|ip(?:\s*address)?)\s*[:=]\s*([^\n\r|]{3,100})"),
        ("port", r"(?:port(?:\s*(?:tls|ntls|ws|ssl|ssh))?)\s*[:=]\s*([0-9,\s/]{2,30})"),
        ("username", r"(?:username|user(?:\s*name)?|account)\s*[:=]\s*([A-Za-z0-9._@-]{3,64})"),
        ("password", r"(?:password|pass|pwd)\s*[:=]\s*([^\s\n\r]{3,64})"),
        ("uuid", r"(?:uuid|id)\s*[:=]\s*([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"),
        ("expired", r"(?:expired?(?:\s*(?:on|date|at))?|active\s*until|valid\s*until)\s*[:=]\s*([^\n\r]{4,50})"),
        ("limit", r"(?:limit(?:\s*ip)?|max\s*login|bandwidth|quota)\s*[:=]\s*([^\n\r]{2,40})"),
        ("path", r"(?:path|ws\s*path)\s*[:=]\s*(/[^\s\n\r]{0,80})"),
        ("sni", r"(?:sni|bug\s*host)\s*[:=]\s*([^\s\n\r]{3,80})"),
    ]
    for key, pat in field_patterns:
        m = re.search(pat, clean_text or "", re.IGNORECASE)
        if m:
            val = m.group(1).strip().strip("`*")
            if val:
                details[key] = val

    # Also catch standalone UUID if labeled slightly differently
    if "uuid" not in details:
        um = re.search(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b", clean_text or "")
        if um:
            details["uuid"] = um.group(0)

    return raw_configs, details


def _resolve_project_gemini_keys() -> List[str]:
    keys: List[str] = []
    raw_multi = (os.getenv("GEMINI_API_KEYS") or "").strip()
    if raw_multi:
        for k in re.split(r"[,;\s]+", raw_multi):
            k = k.strip()
            if k and k not in keys:
                keys.append(k)
    for env_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY_2"):
        val = (os.getenv(env_name) or "").strip()
        if val and val not in keys:
            keys.append(val)
    return keys


def _extract_vpn_details_with_gemini_sync(
    clean_text: str,
    submitted_username: str,
    submitted_password: str,
) -> Optional[Dict[str, Any]]:
    """
    Uses the project's existing Gemini API keys to extract VPN account credentials & config links
    from non-standard HTML response text (strictly capped at 4,000 chars).
    """
    keys = _resolve_project_gemini_keys()
    if not keys or not clean_text:
        return None
    excerpt = clean_text[:4000]
    sys_prompt = (
        "You extract VPN/SSH/V2Ray account registration results from website text.\n"
        "Return STRICT JSON ONLY with keys:\n"
        '{"is_success": true/false, "error_reason_kh": "<short Khmer reason if failed else empty>", '
        '"configs": ["vmess://...", "vless://...", "trojan://...", "ss://..."], '
        '"details": {"host": "", "port": "", "username": "", "password": "", "uuid": "", "expired": "", "limit": "", "path": "", "sni": ""}}\n'
        "Only extract values actually present in the provided text. Never invent fake configs."
    )
    user_prompt = (
        f"Submitted username: {submitted_username}\n"
        f"Submitted password: {submitted_password or '(none)'}\n\n"
        f"Website response text (max 4000 chars):\n{excerpt}"
    )
    payload = {
        "system_instruction": {"parts": [{"text": sys_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": 1024,
            "responseMimeType": "application/json",
        },
    }
    for model_id in ("gemini-2.5-flash", "gemini-2.0-flash"):
        for key in keys:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent?key={key}"
            try:
                r = requests.post(
                    url,
                    json=payload,
                    headers={"Content-Type": "application/json; charset=utf-8"},
                    timeout=15,
                )
                if r.status_code == 200:
                    cands = (r.json() or {}).get("candidates") or []
                    if cands:
                        parts = (cands[0].get("content") or {}).get("parts") or []
                        txt = "".join(
                            p.get("text", "")
                            for p in parts
                            if isinstance(p, dict) and p.get("text") and not p.get("thought")
                        ).strip()
                        if txt:
                            if txt.startswith("```"):
                                txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.IGNORECASE).strip()
                            parsed = json.loads(txt)
                            if isinstance(parsed, dict):
                                return parsed
            except Exception:
                continue
    return None


async def register_vpn_account(
    server_url: str,
    custom_username: Optional[str] = None,
    custom_password: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Lightweight automated VPN website account registrar:
    1) Fetches `server_url` with `httpx.AsyncClient(follow_redirects=True, timeout=20.0)` + Cookies.
    2) Checks for Cloudflare / reCAPTCHA / hCaptcha and stops cleanly if protected.
    3) Parses the `<form>` including all hidden CSRF/server inputs.
    4) Auto-generates unique Username/Password when omitted.
    5) Submits the form (`POST`/`GET`) with `Referer` header (retries once with new username if taken).
    6) Extracts `vmess://`, `vless://`, `trojan://`, `ss://` configs & account fields via Regex + Gemini fallback.
    """
    norm_url = normalize_server_url(server_url)
    if not norm_url:
        return {
            "ok": False,
            "status": "error",
            "captcha_type": None,
            "server_url": server_url,
            "action_url": "",
            "username": "",
            "password": "",
            "configs": [],
            "account_details": {},
            "message_kh": "Link Server VPN មិនត្រឹមត្រូវទេ។ សូមផ្ញើ Link ដែលចាប់ផ្ដើមដោយ `https://` ។",
            "raw_excerpt": "",
        }

    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=20.0,
            headers=dict(_BROWSER_HEADERS),
        ) as client:
            # Step 1: GET initial registration page
            try:
                get_resp = await client.get(norm_url)
            except httpx.TimeoutException:
                return {
                    "ok": False,
                    "status": "network_error",
                    "captcha_type": None,
                    "server_url": norm_url,
                    "action_url": "",
                    "username": "",
                    "password": "",
                    "configs": [],
                    "account_details": {},
                    "message_kh": "Website Server VPN ឆ្លើយតបយឺតលើស ២០ វិនាទី (Timeout)។ សូមសាកល្បងម្ដងទៀត ឬប្ដូរ Server។",
                    "raw_excerpt": "",
                }
            except Exception as ne:
                return {
                    "ok": False,
                    "status": "network_error",
                    "captcha_type": None,
                    "server_url": norm_url,
                    "action_url": "",
                    "username": "",
                    "password": "",
                    "configs": [],
                    "account_details": {},
                    "message_kh": f"មិនអាចភ្ជាប់ទៅ Website Server VPN បានទេ៖ {ne}",
                    "raw_excerpt": "",
                }

            effective_url = str(get_resp.url)
            initial_html = get_resp.text or ""

            # Step 2: Detect CAPTCHA / Anti-Bot before attempting form submission
            captcha_type = detect_captcha_or_antibot(
                initial_html,
                status_code=get_resp.status_code,
                headers=dict(get_resp.headers),
            )
            if captcha_type:
                return {
                    "ok": False,
                    "status": "captcha_blocked",
                    "captcha_type": captcha_type,
                    "server_url": effective_url,
                    "action_url": "",
                    "username": "",
                    "password": "",
                    "configs": [],
                    "account_details": {},
                    "message_kh": (
                        f"Website នេះជាប់ប្រព័ន្ធការពារ **{captcha_type}** — "
                        "មិនអាចចុះឈ្មោះស្វ័យប្រវត្តិដោយគ្មាន CAPTCHA Solver Key បានទេ។ "
                        "សូមបើក Link ចុះឈ្មោះដោយផ្ទាល់ ឬប្រើ Server VPN ដែលគ្មាន CAPTCHA។"
                    ),
                    "raw_excerpt": "",
                }

            # Step 2B: Detect Sign In / Login Redirect or Member Wall (e.g. OpenTunnel)
            login_reason = detect_login_required(norm_url, effective_url, initial_html)
            if login_reason:
                return {
                    "ok": False,
                    "status": "login_required",
                    "captcha_type": None,
                    "server_url": effective_url,
                    "action_url": "",
                    "username": "",
                    "password": "",
                    "configs": [],
                    "account_details": {},
                    "message_kh": (
                        f"Website នេះតម្រូវឱ្យចូលគណនី ({login_reason}) ជាមុនសិន — "
                        "មិនអាចចុះឈ្មោះគណនី VPN ដោយផ្ទាល់បានទេ។ "
                        "សូមបើក Link ដើម្បី Login ដោយផ្ទាល់ ឬប្រើ Link Server VPN ដែលអនុញ្ញាតឱ្យបង្កើតគណនីដោយមិនបាច់ Login!"
                    ),
                    "raw_excerpt": "",
                }

            # Step 3: Parse registration HTML form
            form_info = parse_vpn_registration_form(initial_html, effective_url)
            if not form_info:
                return {
                    "ok": False,
                    "status": "form_not_found",
                    "captcha_type": None,
                    "server_url": effective_url,
                    "action_url": "",
                    "username": "",
                    "password": "",
                    "configs": [],
                    "account_details": {},
                    "message_kh": (
                        "រកមិនឃើញទម្រង់ `<form>` ចុះឈ្មោះគណនី (ប្រអប់ Username) នៅលើទំព័រនេះទេ។ "
                        "សូមពិនិត្យថា Link នោះជាទំព័រចុះឈ្មោះផ្ទាល់ (មិនមែនទំព័រដើម ឬទំព័រដែលត្រូវការ Login)។"
                    ),
                    "raw_excerpt": _html_to_clean_text(initial_html, max_chars=500),
                }

            if form_info.get("has_captcha_input"):
                return {
                    "ok": False,
                    "status": "captcha_blocked",
                    "captcha_type": "Form Image/Text CAPTCHA",
                    "server_url": effective_url,
                    "action_url": form_info["action_url"],
                    "username": "",
                    "password": "",
                    "configs": [],
                    "account_details": {},
                    "message_kh": (
                        "ទម្រង់ចុះឈ្មោះនេះមានប្រអប់ **CAPTCHA** — "
                        "មិនអាចចុះឈ្មោះស្វ័យប្រវត្តិដោយគ្មាន CAPTCHA Solver Key បានទេ។"
                    ),
                    "raw_excerpt": "",
                }

            # Step 4 & 5: Fill form & submit (retry once automatically with a fresh username if username taken)
            chosen_username = (custom_username or "").strip() or generate_random_username()
            has_pass_field = bool(form_info.get("password_field"))
            chosen_password = (
                ((custom_password or "").strip() or generate_random_password())
                if has_pass_field
                else (custom_password or "").strip()
            )
            retried_for_duplicate = False
            parsed_origin = urlparse(effective_url)
            origin_header = f"{parsed_origin.scheme}://{parsed_origin.netloc}"

            for attempt in range(2):
                payload = dict(form_info["fields"])
                payload[form_info["username_field"]] = chosen_username
                if form_info.get("password_field"):
                    payload[form_info["password_field"]] = chosen_password
                if form_info.get("bug_sni_field"):
                    bf = form_info["bug_sni_field"]
                    if not payload.get(bf) and form_info.get("bug_sni_required"):
                        payload[bf] = parsed_origin.hostname or "www.google.com"
                if form_info.get("email_field"):
                    ef = form_info["email_field"]
                    if not payload.get(ef) and form_info.get("email_required"):
                        payload[ef] = f"{chosen_username}@example.com"

                submit_headers = {
                    "Referer": effective_url,
                    "Origin": origin_header,
                }
                if form_info.get("meta_csrf"):
                    submit_headers["X-CSRF-TOKEN"] = form_info["meta_csrf"]

                action_url = form_info["action_url"]
                method = form_info["method"]
                if method == "GET":
                    sub_resp = await client.get(action_url, params=payload, headers=submit_headers)
                else:
                    sub_resp = await client.post(action_url, data=payload, headers=submit_headers)

                resp_html = sub_resp.text or ""
                post_captcha = detect_captcha_or_antibot(
                    resp_html,
                    status_code=sub_resp.status_code,
                    headers=dict(sub_resp.headers),
                )
                if post_captcha:
                    return {
                        "ok": False,
                        "status": "captcha_blocked",
                        "captcha_type": post_captcha,
                        "server_url": effective_url,
                        "action_url": action_url,
                        "username": chosen_username,
                        "password": chosen_password,
                        "configs": [],
                        "account_details": {},
                        "message_kh": (
                            f"Website នេះជាប់ប្រព័ន្ធការពារ **{post_captcha}** ពេលបញ្ជូនទម្រង់ — "
                            "មិនអាចចុះឈ្មោះស្វ័យប្រវត្តិដោយគ្មាន CAPTCHA Solver Key បានទេ។"
                        ),
                        "raw_excerpt": "",
                    }

                post_login = detect_login_required(action_url, str(sub_resp.url), resp_html)
                if post_login:
                    return {
                        "ok": False,
                        "status": "login_required",
                        "captcha_type": None,
                        "server_url": str(sub_resp.url),
                        "action_url": action_url,
                        "username": chosen_username,
                        "password": chosen_password,
                        "configs": [],
                        "account_details": {},
                        "message_kh": (
                            f"Website នេះបានបញ្ជូនទៅផ្ទាំង Sign In / Login ({post_login}) — "
                            "តម្រូវឱ្យចូលគណនីជាមុនសិន មិនអាចចុះឈ្មោះដោយផ្ទាល់បានទេ។"
                        ),
                        "raw_excerpt": "",
                    }

                clean_resp = _html_to_clean_text(resp_html, max_chars=4000)

                # Check Server Full / Limit Reached
                if _SERVER_FULL_RE.search(clean_resp):
                    return {
                        "ok": False,
                        "status": "server_full",
                        "captcha_type": None,
                        "server_url": effective_url,
                        "action_url": action_url,
                        "username": chosen_username,
                        "password": chosen_password,
                        "configs": [],
                        "account_details": {},
                        "message_kh": "Server VPN នេះពេញហើយ (Server Full / Limit Reached) មិនអាចបង្កើតគណនីថ្មីបានទេនៅពេលនេះ។ សូមសាកល្បង Server ផ្សេង!",
                        "raw_excerpt": clean_resp[:600],
                    }

                # Check Username Already Taken -> auto-retry ONCE with a fresh username
                if _USERNAME_TAKEN_RE.search(clean_resp):
                    if attempt == 0:
                        retried_for_duplicate = True
                        chosen_username = generate_random_username()
                        # Refresh CSRF/hidden fields if the server returned the form again
                        refreshed_form = parse_vpn_registration_form(resp_html, str(sub_resp.url))
                        if refreshed_form:
                            form_info = refreshed_form
                        continue
                    return {
                        "ok": False,
                        "status": "username_taken",
                        "captcha_type": None,
                        "server_url": effective_url,
                        "action_url": action_url,
                        "username": chosen_username,
                        "password": chosen_password,
                        "configs": [],
                        "account_details": {},
                        "message_kh": f"Username `{chosen_username}` មានគេប្រើរួចហើយ (បានសាកបង្កើតឈ្មោះថ្មីម្ដងទៀតតែនៅតែជាប់)។ សូមសាកវាយ Username ផ្សេង!",
                        "raw_excerpt": clean_resp[:600],
                    }

                # Step 6: Extract configs & account details via Regex
                configs, details = extract_vpn_configs_and_details(resp_html, clean_resp)
                looks_like_success = bool(configs) or bool(details.get("uuid")) or bool(
                    _SUCCESS_HINT_RE.search(clean_resp)
                )

                # Gemini fallback extraction when HTML layout is non-standard or missing configs/details
                gemini_err_kh = ""
                if (not configs) or (len(details) < 2):
                    g_res = await asyncio.to_thread(
                        _extract_vpn_details_with_gemini_sync,
                        clean_resp,
                        chosen_username,
                        chosen_password,
                    )
                    if isinstance(g_res, dict):
                        for gc_uri in g_res.get("configs") or []:
                            s_uri = str(gc_uri or "").strip()
                            if _VPN_CONFIG_URI_RE.match(s_uri) and s_uri not in configs:
                                configs.append(s_uri)
                        g_det = g_res.get("details")
                        if isinstance(g_det, dict):
                            for dk, dv in g_det.items():
                                sv = str(dv or "").strip()
                                if sv and dk not in details:
                                    details[dk] = sv
                        if g_res.get("is_success"):
                            looks_like_success = True
                        elif g_res.get("error_reason_kh"):
                            gemini_err_kh = str(g_res["error_reason_kh"]).strip()

                if looks_like_success or configs or details.get("host") or details.get("uuid"):
                    details.setdefault("username", chosen_username)
                    if chosen_password:
                        details.setdefault("password", chosen_password)
                    note = (
                        " (Username ដើមមានគេប្រើរួច ដូច្នេះប្រព័ន្ធបានបង្កើតឈ្មោះថ្មីជំនួសដោយស្វ័យប្រវត្តិ)"
                        if retried_for_duplicate
                        else ""
                    )
                    return {
                        "ok": True,
                        "status": "success",
                        "captcha_type": None,
                        "server_url": effective_url,
                        "action_url": action_url,
                        "username": details.get("username") or chosen_username,
                        "password": details.get("password") or chosen_password,
                        "configs": configs,
                        "account_details": details,
                        "message_kh": f"ចុះឈ្មោះគណនី VPN ជោគជ័យ!{note}",
                        "raw_excerpt": clean_resp[:800],
                    }

                return {
                    "ok": False,
                    "status": "error",
                    "captcha_type": None,
                    "server_url": effective_url,
                    "action_url": action_url,
                    "username": chosen_username,
                    "password": chosen_password,
                    "configs": [],
                    "account_details": details,
                    "message_kh": (
                        gemini_err_kh
                        or "បានបញ្ជូនទម្រង់ទៅ Server ហើយ តែមិនទទួលបានព័ត៌មានគណនី ឬ Config មកវិញទេ (Website អាចតម្រូវការផ្ទៀងផ្ទាត់បន្ថែម ឬកំពុងមានបញ្ហា)។"
                    ),
                    "raw_excerpt": clean_resp[:600],
                }
    except Exception as e:
        return {
            "ok": False,
            "status": "error",
            "captcha_type": None,
            "server_url": norm_url,
            "action_url": "",
            "username": "",
            "password": "",
            "configs": [],
            "account_details": {},
            "message_kh": f"មានកំហុសបច្ចេកទេសពេលចុះឈ្មោះ VPN៖ {e}",
            "raw_excerpt": "",
        }


def format_vpn_result_html(result: Dict[str, Any]) -> str:
    """Formats `register_vpn_account` output into crisp Telegram HTML with 1-tap copy `<code>` blocks."""
    esc = _html.escape
    if not result.get("ok"):
        st = result.get("status", "error")
        icon = (
            "🛡️"
            if st == "captcha_blocked"
            else ("🔐" if st == "login_required" else ("🚫" if st == "server_full" else "❌"))
        )
        lines = [f"{icon} <b>ចុះឈ្មោះគណនី VPN មិនជោគជ័យ</b>"]
        if result.get("captcha_type"):
            lines.append(f"• <b>ប្រព័ន្ធការពារ:</b> <code>{esc(str(result['captcha_type']))}</code>")
        lines.append(f"• <b>មូលហេតុ:</b> {esc(str(result.get('message_kh') or 'មានបញ្ហាមិនស្គាល់'))}")
        if result.get("server_url"):
            lines.append(f"• <b>Server:</b> {esc(str(result['server_url']))}")
        return "\n".join(lines)

    details: Dict[str, str] = result.get("account_details") or {}
    configs: List[str] = result.get("configs") or []
    lines = [
        f"✅ <b>{esc(str(result.get('message_kh') or 'ចុះឈ្មោះគណនី VPN ជោគជ័យ!'))}</b>\n",
    ]
    label_map = [
        ("host", "🌐 Host / IP"),
        ("port", "🔌 Port"),
        ("username", "👤 Username"),
        ("password", "🔑 Password"),
        ("uuid", "🆔 UUID"),
        ("sni", "🛰️ SNI / Bug Host"),
        ("path", "📂 Path"),
        ("expired", "⏳ ថ្ងៃផុតកំណត់"),
        ("limit", "📊 Limit"),
    ]
    for k, lbl in label_map:
        v = str(details.get(k) or "").strip()
        if v:
            lines.append(f"• <b>{lbl}:</b> <code>{esc(v)}</code>")

    if configs:
        lines.append("\n📋 <b>កូដ Config VPN (ចុច ១ ដងដើម្បី Copy):</b>")
        for idx, cfg in enumerate(configs[:4], start=1):
            proto = cfg.split("://", 1)[0].upper()
            lines.append(f"{idx}. <b>{esc(proto)}:</b>\n<code>{esc(cfg)}</code>")
    elif result.get("raw_excerpt"):
        excerpt = str(result["raw_excerpt"])[:900]
        lines.append(f"\n📝 <b>ព័ត៌មានពី Server:</b>\n<code>{esc(excerpt)}</code>")

    full = "\n".join(lines)
    if len(full) > 3950:
        full = full[:3940] + "\n..."
    return full


def _run_async_coro_safely(coro: Any) -> Any:
    """Runs an async coroutine safely from synchronous `bot_core.py` (works with or without an active loop)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def dispatch_vpn_command(
    bot: Any,
    chat_id: int,
    message_id: int,
    raw_text: str,
) -> bool:
    """
    Handles `/vpn <link_server> [username] [password]` inside `bot_core.py`:
    1) Sends status message `⏳ កំពុងចូលចុះឈ្មោះលើ Server VPN...`
    2) Calls `register_vpn_account(...)`
    3) Edits the status message into the final copy-ready HTML result.
    """
    parts = (raw_text or "").strip().split()
    if len(parts) < 2:
        usage_html = (
            "🛡️ <b>របៀបប្រើពាក្យបញ្ជា <code>/vpn</code> ចុះឈ្មោះគណនី VPN ស្វ័យប្រវត្តិ៖</b>\n\n"
            "• <code>/vpn &lt;link_server&gt;</code> — Bot បង្កើត Username/Password ស្វ័យប្រវត្តិ\n"
            "• <code>/vpn &lt;link_server&gt; &lt;username&gt;</code> — កំណត់ Username ផ្ទាល់ខ្លួន\n"
            "• <code>/vpn &lt;link_server&gt; &lt;username&gt; &lt;password&gt;</code> — កំណត់ទាំង Username និង Password\n\n"
            "💡 <i>Bot នឹងស្រង់ព័ត៌មានគណនី និងកូដ Config (<code>vmess://</code>, <code>vless://</code>, <code>trojan://</code>, <code>ss://</code>) ដាក់ក្នុងប្រអប់ចុច Copy ១ ដង!</i>"
        )
        bot.send_message(chat_id, usage_html, reply_to_message_id=message_id, parse_mode="HTML")
        return True

    server_url = parts[1].strip()
    custom_username = parts[2].strip() if len(parts) >= 3 else None
    custom_password = parts[3].strip() if len(parts) >= 4 else None

    status_msg_id = bot.send_message_with_id(
        chat_id,
        "⏳ កំពុងចូលចុះឈ្មោះលើ Server VPN...",
        reply_to_message_id=message_id,
    )
    try:
        result = _run_async_coro_safely(
            register_vpn_account(
                server_url=server_url,
                custom_username=custom_username,
                custom_password=custom_password,
            )
        )
        final_html = format_vpn_result_html(result)
    except Exception as e:
        final_html = f"❌ <b>មានបញ្ហាក្នុងការចុះឈ្មោះ VPN:</b> <code>{_html.escape(str(e))}</code>"

    if status_msg_id:
        edited = bot.edit_message_text(chat_id, status_msg_id, final_html, parse_mode="HTML")
        if not edited:
            bot.send_message(chat_id, final_html, reply_to_message_id=message_id, parse_mode="HTML")
    else:
        bot.send_message(chat_id, final_html, reply_to_message_id=message_id, parse_mode="HTML")
    return True
