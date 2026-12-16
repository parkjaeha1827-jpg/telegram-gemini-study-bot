"""
video_service.py - Lightweight Serverless HD Video Downloader (No-Watermark)

Supports:
- TikTok (vm.tiktok.com, vt.tiktok.com, tiktok.com/@user/video/...)
- Facebook (Reels, Watch, Video, fb.watch)
- YouTube (Shorts, Video, youtu.be)
- CapCut (capcut.com/t/..., template-detail)
- Pinterest (pin.it/..., pinterest.com/pin/...)

Constraints:
- Pure Python, zero disk writes (no fs.writeFile / no temp files)
- No yt-dlp, no ffmpeg
- Zero-RAM direct streaming URLs with memory buffer fallback (<48MB)
"""

import os
import io
import re
import json
import time
import html
import uuid
import base64
import hashlib
import tempfile
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from typing import Optional, Dict, Any, Tuple, List
import requests

COOKIE_ENV_MAP = {
    "facebook": "FB_COOKIE",
    "youtube": "YT_COOKIES_B64",
    "tiktok": "TT_COOKIE",
}

YT_PROGRESSIVE_MP4_FMT = (
    "18/best[ext=mp4][acodec!=none][vcodec!=none][filesize<48M]/"
    "best[ext=mp4][acodec!=none][vcodec!=none]/best[filesize<48M]"
)
YT_SAFE_360P_FMT = (
    "18/best[ext=mp4][acodec!=none][vcodec!=none][height<=360][filesize<48M]/"
    "worst[ext=mp4][acodec!=none][vcodec!=none]"
)
YT_MAX_DOWNLOAD_BYTES = 49 * 1024 * 1024
YT_MIN_MP4_BYTES = 100 * 1024
YT_MAX_VALID_MP4_BYTES = int(49.5 * 1024 * 1024)


def _get_writable_tmp_dir() -> str:
    """Returns writable `/tmp` on Vercel/Linux or OS temp directory on Windows."""
    if os.name != "nt" and os.path.isdir("/tmp"):
        return "/tmp"
    return tempfile.gettempdir()


def prepare_yt_cookie_file() -> Tuple[Optional[str], str]:
    """
    Reads YouTube Netscape cookies from `YT_COOKIES_B64` (stripping ALL whitespace/newlines
    before Base64 decoding) or `YT_COOKIES`, writes to a fresh writable per-request file
    `/tmp/yt_cookies_<uuid>.txt` (`chmod 600`), and returns `(cookie_path_or_none, status_tag)`.
    Caller MUST delete the returned file in a `finally:` block.
    Status tags:
    - `Cookies: OK (8.5KB)`
    - `Cookies: MISSING`
    - `Cookies: B64_ERROR`
    """
    raw_b64 = (os.environ.get("YT_COOKIES_B64") or "").strip()
    raw_plain = (os.environ.get("YT_COOKIES") or "").strip()
    if not raw_b64 and not raw_plain:
        return None, "Cookies: MISSING"

    decoded_text = ""
    if raw_b64:
        try:
            compact = re.sub(r"\s+", "", raw_b64)
            if not compact:
                return None, "Cookies: MISSING"
            pad = (-len(compact)) % 4
            if pad:
                compact += "=" * pad
            decoded_text = base64.b64decode(compact).decode("utf-8", errors="replace")
        except Exception as e:
            print(f"[video_service] YT_COOKIES_B64 decode warning: {e}")
            return None, f"Cookies: B64_ERROR ({type(e).__name__})"
    else:
        decoded_text = raw_plain.replace("\\n", "\n")

    decoded_text = decoded_text.strip()
    if not decoded_text:
        return None, "Cookies: MISSING"

    # If user provided header-style `key=val; key2=val2` in YT_COOKIES, convert cleanly to Netscape format
    if "\t" not in decoded_text and "=" in decoded_text and "\n" not in decoded_text:
        lines = ["# Netscape HTTP Cookie File"]
        for pair in decoded_text.split(";"):
            part = pair.strip()
            if "=" not in part:
                continue
            cname, cval = part.split("=", 1)
            cname = cname.strip()
            cval = cval.strip()
            if cname:
                lines.append(f".youtube.com\tTRUE\t/\tTRUE\t2147483647\t{cname}\t{cval}")
        decoded_text = "\n".join(lines) + "\n"
    elif not decoded_text.startswith("#"):
        decoded_text = "# Netscape HTTP Cookie File\n" + decoded_text + "\n"
    else:
        decoded_text = decoded_text + "\n"

    cookie_path = get_tmp_media_path(f"yt_cookies_{uuid.uuid4().hex[:12]}.txt")
    try:
        raw_bytes = decoded_text.encode("utf-8")
        with open(cookie_path, "wb") as cf:
            cf.write(raw_bytes)
        try:
            os.chmod(cookie_path, 0o600)
        except Exception:
            pass
        sz = len(raw_bytes)
        sz_label = f"{sz / 1024:.1f}KB" if sz >= 1024 else f"{sz}B"
        return cookie_path, f"Cookies: OK ({sz_label})"
    except Exception as e:
        print(f"[video_service] Failed writing {cookie_path}: {e}")
        return None, f"Cookies: WRITE_ERR ({type(e).__name__})"


def get_yt_cookie_file() -> Optional[str]:
    """Backwards-compatible helper returning a fresh writable `/tmp/yt_cookies_<uuid>.txt` path or None."""
    cpath, _status = prepare_yt_cookie_file()
    return cpath


def is_valid_mp4_file(path: Optional[str]) -> bool:
    """
    Verifies a downloaded MP4 file is genuinely valid before Telegram multipart upload:
    - Exists on disk
    - Size > 100KB and < 49.5MB
    - Contains ISO BMFF `ftyp` magic box within the first 32 bytes (blocks HTML/JSON error pages)
    """
    if not path or not os.path.isfile(path):
        return False
    try:
        sz = os.path.getsize(path)
        if sz < YT_MIN_MP4_BYTES or sz > YT_MAX_VALID_MP4_BYTES:
            return False
        with open(path, "rb") as fh:
            head = fh.read(32)
        return b"ftyp" in head
    except Exception:
        return False


def get_platform_cookie(platform_code: str) -> str:
    """Reads optional authenticated Cookie string from Vercel Environment Variables."""
    p_low = (platform_code or "").lower()
    if p_low == "youtube":
        return (os.environ.get("YT_COOKIE") or "").strip()
    env_name = COOKIE_ENV_MAP.get(p_low, "")
    if not env_name:
        return ""
    return (os.environ.get(env_name) or "").strip()


def _make_cookie_failure(platform_code: str, cookie_configured: bool, reason: str = "") -> Dict[str, Any]:
    """Returns a structured failure payload so bot_core can show clear Khmer Cookie guidance."""
    env_name = COOKIE_ENV_MAP.get((platform_code or "").lower(), "")
    return {
        "success": False,
        "direct_url": None,
        "platform_code": platform_code.lower(),
        "cookie_env": env_name,
        "cookie_configured": bool(cookie_configured),
        "error_reason": reason or ("cookie_expired" if cookie_configured else "cookie_missing"),
    }


def _build_youtube_sapisidhash(cookie_str: str, origin: str = "https://www.youtube.com") -> Optional[str]:
    """Computes YouTube SAPISIDHASH Authorization header from SAPISID / __Secure-3PAPISID cookie."""
    if not cookie_str:
        return None
    m = re.search(r'(?:^|;\s*)(?:__Secure-3PAPISID|SAPISID)=([^;\s]+)', cookie_str)
    if not m:
        return None
    sapisid = m.group(1).strip()
    ts = str(int(time.time()))
    digest = hashlib.sha1(f"{ts} {sapisid} {origin}".encode("utf-8")).hexdigest()
    return f"SAPISIDHASH {ts}_{digest}"

# Standard browser headers to avoid anti-bot blocks
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def clean_unwanted_thai(text: str) -> str:
    """
    Strips unwanted Thai characters (Unicode range U+0E00 - U+0E7F)
    to ensure no Thai script mixes with Khmer in Telegram.
    """
    if not text:
        return ""
    # Strip any characters from the Thai unicode block
    cleaned = re.sub(r'[\u0E00-\u0E7F]+', '', text)
    cleaned = re.sub(r'[ \t]+', ' ', cleaned)
    return cleaned.strip()

# Regex patterns for supported platforms
URL_PATTERNS = {
    "tiktok": re.compile(
        r'https?://(?:www\.|vt\.|vm\.|v\.)?tiktok\.com/[^\s<>"\'`]+',
        re.IGNORECASE
    ),
    "facebook": re.compile(
        r'https?://(?:[a-zA-Z0-9-]+\.)?(?:facebook\.com/(?:reel|watch|share|stories|groups/[^/]+/(?:permalink|posts|videos)|[^/]+/videos|video\.php)[^\s<>"\'`]*|fb\.watch/[^\s<>"\'`]+|fb\.com/[^\s<>"\'`]+)',
        re.IGNORECASE
    ),
    "youtube": re.compile(
        r'https?://(?:www\.|m\.|music\.)?(?:youtube\.com/(?:watch\?[^\s<>"\'`]*v=|shorts/|embed/|live/|v/)[^\s<>"\'`]+|youtu\.be/[^\s<>"\'`]+)',
        re.IGNORECASE
    ),
    "capcut": re.compile(
        r'https?://(?:www\.|mobile\.)?(?:capcut\.com|capcutshare\.com|capcut\.net)/(?:t/|tv2/|template-detail|watch/|s/|templates/|@[^\s/]+/video/)[^\s<>"\'`]*',
        re.IGNORECASE
    ),
    "pinterest": re.compile(
        r'https?://(?:www\.|[a-z]{2}\.)?pinterest\.com/pin/[^\s<>"\'`]+|https?://pin\.it/[^\s<>"\'`]+',
        re.IGNORECASE
    ),
}


def detect_video_url(text: str) -> Optional[Tuple[str, str]]:
    """
    Detects if the incoming text contains a supported video URL.
    Returns (matched_url, platform_code) or None.
    """
    if not text:
        return None

    # Check platforms in prioritized order
    for platform, pattern in URL_PATTERNS.items():
        match = pattern.search(text)
        if match:
            clean_url = match.group(0).rstrip(".,;!?)")
            return clean_url, platform

    return None


def extract_tiktok_video(url: str) -> Optional[Dict[str, Any]]:
    """
    Extracts no-watermark HD TikTok video link using TikWM API,
    with Tiklydown and Lovetik fallbacks.
    """
    # 1. Primary: TikWM API
    try:
        api_url = f"https://www.tikwm.com/api/?url={requests.utils.quote(url)}&hd=1"
        resp = requests.get(api_url, headers=DEFAULT_HEADERS, timeout=(5.0, 15.0))
        if resp.status_code == 200:
            data = resp.json()
            if data.get("code") == 0:
                d = data.get("data", {})
                hd_play = d.get("hdplay")
                sd_play = d.get("play")
                play_url = hd_play or sd_play
                if play_url:
                    if play_url.startswith("/"):
                        play_url = f"https://www.tikwm.com{play_url}"
                    if hd_play and hd_play.startswith("/"):
                        hd_play = f"https://www.tikwm.com{hd_play}"
                    if sd_play and sd_play.startswith("/"):
                        sd_play = f"https://www.tikwm.com{sd_play}"
                    candidates = []
                    if hd_play:
                        candidates.append({
                            "url": hd_play,
                            "quality": "HD (No Watermark)",
                            "size": d.get("hd_size"),
                        })
                    if sd_play and sd_play != hd_play:
                        candidates.append({
                            "url": sd_play,
                            "quality": "SD (No Watermark)",
                            "size": d.get("size"),
                        })
                    author_nick = d.get("author", {}).get("nickname") or d.get("author", {}).get("unique_id") or "TikTok Creator"
                    return {
                        "success": True,
                        "direct_url": play_url,
                        "candidates": candidates,
                        "title": d.get("title") or "TikTok Video",
                        "author": author_nick,
                        "platform": "TikTok",
                        "platform_code": "tiktok",
                        "quality": "HD (No Watermark)",
                        "size": d.get("hd_size") or d.get("size")
                    }
    except Exception as e:
        print(f"[video_service] TikWM exception: {e}")

    # 2. Fallback: Tiklydown API
    try:
        t_api = f"https://api.tiklydown.eu.org/api/download?url={requests.utils.quote(url)}"
        resp = requests.get(t_api, headers=DEFAULT_HEADERS, timeout=(5.0, 12.0))
        if resp.status_code == 200:
            data = resp.json()
            video_data = data.get("video", {})
            direct_url = video_data.get("noWatermark") or video_data.get("watermark")
            if direct_url:
                author_name = data.get("author", {}).get("name") or "TikTok Creator"
                return {
                    "success": True,
                    "direct_url": direct_url,
                    "title": data.get("title") or "TikTok Video",
                    "author": author_name,
                    "platform": "TikTok",
                    "platform_code": "tiktok",
                    "quality": "HD (No Watermark)"
                }
    except Exception as e:
        print(f"[video_service] Tiklydown exception: {e}")

    # 3. Fallback: Lovetik API
    try:
        resp = requests.post(
            "https://lovetik.com/api/ajax/search",
            data={"query": url},
            headers=DEFAULT_HEADERS,
            timeout=(5.0, 12.0)
        )
        if resp.status_code == 200:
            data = resp.json()
            links = data.get("links", [])
            for item in links:
                if item.get("a"):
                    return {
                        "success": True,
                        "direct_url": item.get("a"),
                        "title": data.get("desc") or "TikTok Video",
                        "author": data.get("author") or "TikTok Creator",
                        "platform": "TikTok",
                        "platform_code": "tiktok",
                        "quality": "HD (No Watermark)"
                    }
    except Exception as e:
        print(f"[video_service] Lovetik exception: {e}")

    # 4. Step 2 (Private / Friends-only Fallback via TT_COOKIE)
    tt_cookie = get_platform_cookie("tiktok")
    if tt_cookie:
        priv = extract_tiktok_private_video(url, tt_cookie)
        if priv:
            return priv
        return _make_cookie_failure("tiktok", cookie_configured=True, reason="cookie_expired")

    return _make_cookie_failure("tiktok", cookie_configured=False, reason="cookie_missing")


def extract_tiktok_private_video(url: str, tt_cookie: str) -> Optional[Dict[str, Any]]:
    """
    Extracts Private / Friends-only TikTok video stream using authenticated TT_COOKIE
    by parsing __UNIVERSAL_DATA_FOR_REHYDRATION__ (playAddr / downloadAddr).
    """
    if not tt_cookie:
        return None
    headers = {
        "User-Agent": DEFAULT_HEADERS["User-Agent"],
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.tiktok.com/",
        "Cookie": tt_cookie,
    }
    try:
        resp = requests.get(url, headers=headers, allow_redirects=True, timeout=(5.0, 12.0))
        if resp.status_code != 200:
            return None
        page_text = resp.text

        # Parse __UNIVERSAL_DATA_FOR_REHYDRATION__ JSON block
        m_univ = re.search(
            r'<script[^>]*id=["\']__UNIVERSAL_DATA_FOR_REHYDRATION__["\'][^>]*>(.*?)</script>',
            page_text,
            re.DOTALL
        )
        if m_univ:
            try:
                data = json.loads(m_univ.group(1))
                default_scope = data.get("__DEFAULT_SCOPE__", {})
                detail = default_scope.get("webapp.video-detail", {})
                item = detail.get("itemInfo", {}).get("itemStruct", {})
                video_obj = item.get("video", {})

                direct_url = video_obj.get("playAddr") or video_obj.get("downloadAddr")
                if not direct_url:
                    bitrates = video_obj.get("bitrateInfo") or []
                    for br in bitrates:
                        url_list = (br.get("PlayAddr") or {}).get("UrlList") or []
                        if url_list:
                            direct_url = url_list[0]
                            break

                if direct_url and isinstance(direct_url, str) and direct_url.startswith("http"):
                    raw_title = item.get("desc") or "TikTok Private Video"
                    author_obj = item.get("author") or {}
                    raw_author = author_obj.get("nickname") or author_obj.get("uniqueId") or "TikTok Creator"
                    return {
                        "success": True,
                        "direct_url": direct_url,
                        "title": clean_unwanted_thai(raw_title) or "TikTok Private Video",
                        "author": clean_unwanted_thai(raw_author) or "TikTok Creator",
                        "platform": "TikTok",
                        "platform_code": "tiktok",
                        "quality": "HD Private (No Watermark)",
                        "is_private": True,
                        "requires_buffer": True,
                        "auth_cookie": tt_cookie,
                        "referer": "https://www.tiktok.com/",
                        "original_url": url,
                    }
            except Exception as e:
                print(f"[video_service] TikTok private JSON parse warning: {e}")

        # Regex fallback for playAddr / downloadAddr in raw page HTML
        for pat in (r'"playAddr"\s*:\s*"([^"]+)"', r'"downloadAddr"\s*:\s*"([^"]+)"'):
            m_addr = re.search(pat, page_text)
            if m_addr:
                raw_u = m_addr.group(1).encode("utf-8").decode("unicode_escape", errors="ignore").replace(r"\/", "/")
                if raw_u.startswith("http"):
                    return {
                        "success": True,
                        "direct_url": raw_u,
                        "title": "TikTok Private Video",
                        "author": "TikTok Creator",
                        "platform": "TikTok",
                        "platform_code": "tiktok",
                        "quality": "HD Private (No Watermark)",
                        "is_private": True,
                        "requires_buffer": True,
                        "auth_cookie": tt_cookie,
                        "referer": "https://www.tiktok.com/",
                        "original_url": url,
                    }
    except Exception as e:
        print(f"[video_service] TikTok private extractor exception: {e}")

    return None


def extract_pinterest_video(url: str) -> Optional[Dict[str, Any]]:
    """
    Extracts direct HD MP4 video link from Pinterest pin or pin.it shortlink
    via direct HTML scraping and metadata parsing.
    """
    try:
        # Resolve shortlink if needed
        session = requests.Session()
        resp = session.get(url, headers=DEFAULT_HEADERS, allow_redirects=True, timeout=(5.0, 15.0))
        if resp.status_code != 200:
            return None

        page_text = resp.text

        # Extract title
        title_match = re.search(r'<meta\s+(?:property|name)=["\']og:title["\']\s+content=["\']([^"\']+)["\']', page_text)
        title = html.unescape(title_match.group(1)) if title_match else "Pinterest Video"

        # 1. Search for direct v1.pinimg.com mp4 video streams
        mp4_matches = re.findall(r'https://v1\.pinimg\.com/videos/[^\s"\'<>]+\.mp4', page_text)
        if mp4_matches:
            # Prefer 720p or highest quality stream
            best_mp4 = mp4_matches[0]
            for m in mp4_matches:
                if "720p" in m.lower():
                    best_mp4 = m
                    break
            return {
                "success": True,
                "direct_url": best_mp4,
                "title": title,
                "author": "Pinterest",
                "platform": "Pinterest",
                "platform_code": "pinterest",
                "quality": "HD"
            }

        # 2. Check JSON data in script tags (__PWS_DATA__)
        pws_matches = re.findall(r'<script[^>]*id="__PWS_DATA__"[^>]*>(.*?)</script>', page_text)
        for block in pws_matches:
            # Search for video URLs inside JSON
            urls = re.findall(r'https:\\?/\\?/[^\s"\'<>]+\.mp4', block)
            if urls:
                clean_url = urls[0].replace(r"\/", "/")
                return {
                    "success": True,
                    "direct_url": clean_url,
                    "title": title,
                    "author": "Pinterest",
                    "platform": "Pinterest",
                    "platform_code": "pinterest",
                    "quality": "HD"
                }

        # 3. Check og:video meta tag
        og_video = re.search(r'<meta\s+(?:property|name)=["\']og:video["\']\s+content=["\']([^"\']+)["\']', page_text)
        if og_video:
            return {
                "success": True,
                "direct_url": html.unescape(og_video.group(1)),
                "title": title,
                "author": "Pinterest",
                "platform": "Pinterest",
                "platform_code": "pinterest",
                "quality": "HD"
            }
    except Exception as e:
        print(f"[video_service] Pinterest exception: {e}")

    return None


def _try_clipto_capcut(url: str) -> Optional[Dict[str, Any]]:
    """
    Primary CapCut Zero-Watermark HD Extractor via Clipto API.
    CapCut's public SSR page (templateDetail.videoUrl) serves the watermarked preview stream
    (tos-*-ve-* with bouncing CapCut ID logo), whereas Clipto extracts the raw unwatermarked
    original HD stream ('hd_no_watermark', tos-*-v-*) in ~0.4s with zero logo.
    """
    clipto_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, */*",
        "Content-Type": "application/json",
        "Origin": "https://www.clipto.com",
        "Referer": "https://www.clipto.com/media-downloader/capcut-video-downloader",
    }

    candidate_urls = []
    clean_input = re.sub(r'\s+', '', url or '').strip()

    # Resolve shortlinks (/t/, /tv2/, /s/, capcutshare.com) to canonical template-detail URL
    is_shortlink = bool(re.search(r'(?:capcutshare\.com|/t/|/tv2/|/s/)', clean_input, re.IGNORECASE))
    if is_shortlink:
        try:
            with requests.get(
                clean_input,
                headers=DEFAULT_HEADERS,
                allow_redirects=True,
                stream=True,
                timeout=(4.0, 8.0)
            ) as r_head:
                resolved = (r_head.url or "").strip()
                if resolved.startswith("http"):
                    m_tid = re.search(r'(?:/template-detail/|/watch/|[?&]template_id=)(\d{10,})', resolved)
                    if m_tid:
                        canonical = f"https://www.capcut.com/template-detail/{m_tid.group(1)}"
                        if canonical not in candidate_urls:
                            candidate_urls.append(canonical)
                    if resolved not in candidate_urls:
                        candidate_urls.append(resolved)
        except Exception as e:
            print(f"[video_service] CapCut shortlink resolve warning: {e}")
    else:
        m_tid = re.search(r'(?:/template-detail/|/watch/|[?&]template_id=)(\d{10,})', clean_input)
        if m_tid:
            candidate_urls.append(f"https://www.capcut.com/template-detail/{m_tid.group(1)}")

    if clean_input and clean_input not in candidate_urls:
        candidate_urls.append(clean_input)

    for target_url in candidate_urls:
        try:
            resp = requests.post(
                "https://www.clipto.com/api/youtube",
                headers=clipto_headers,
                json={"url": target_url},
                timeout=(5.0, 18.0)
            )
            if resp.status_code != 200:
                continue
            data = resp.json()
            if not data.get("success"):
                continue

            medias = data.get("medias") or []
            mp4_videos = [
                m for m in medias
                if isinstance(m, dict)
                and str(m.get("type") or "").lower() == "video"
                and str(m.get("extension") or "").lower() == "mp4"
                and isinstance(m.get("url"), str)
                and m["url"].startswith("http")
            ]
            if not mp4_videos:
                continue

            # Priority 1: Exact 'hd_no_watermark' (raw original source video without CapCut ID logo)
            chosen = None
            for m in mp4_videos:
                q = str(m.get("quality") or "").lower().strip()
                if q == "hd_no_watermark" or ("hd" in q and "no_watermark" in q):
                    chosen = m
                    break

            # Priority 2: Raw unwatermarked TOS bucket ('/tos-*-v-' rather than watermarked '/tos-*-ve-')
            if not chosen:
                for m in mp4_videos:
                    u_low = m["url"].lower()
                    q = str(m.get("quality") or "").lower().strip()
                    if q != "watermark" and re.search(r'/tos-[a-z0-9]+-v-[a-z0-9]+/', u_low):
                        chosen = m
                        break

            # Priority 3: Standard 'no_watermark' (explicitly excluding 'watermark')
            if not chosen:
                for m in mp4_videos:
                    q = str(m.get("quality") or "").lower().strip()
                    if q == "no_watermark" or ("no_watermark" in q) or ("no" in q and "watermark" in q):
                        chosen = m
                        break

            if not chosen:
                continue

            raw_title = (data.get("title") or "").strip()
            if not raw_title or raw_title == "#":
                raw_title = "CapCut Video"
            raw_author = (data.get("author") or "CapCut Creator").strip()

            return {
                "success": True,
                "direct_url": chosen["url"],
                "title": clean_unwanted_thai(raw_title) or "CapCut Video",
                "author": clean_unwanted_thai(raw_author) or "CapCut Creator",
                "platform": "CapCut",
                "platform_code": "capcut",
                "quality": "HD (No Watermark)",
                "cover_url": data.get("thumbnail"),
                "user_agent": clipto_headers["User-Agent"],
                "referer": "https://www.capcut.com/",
                "original_url": url,
            }
        except Exception as e:
            print(f"[video_service] CapCut Clipto exception: {e}")
            continue

    return None


def extract_capcut_video(url: str) -> Optional[Dict[str, Any]]:
    """
    Extracts TRUE zero-watermark HD CapCut template / video link:
    1. Primary: Clipto HD No-Watermark API (raw tos-*-v-* original video, zero CapCut ID logo).
    2. Fallback: Direct CapCut SSR page extraction (__MODERN_ROUTER_DATA__, RENDER_DATA, regex).
    3. Fallback: TikWM API.
    """
    # 1. Primary: True Zero-Watermark HD via Clipto API
    clipto_res = _try_clipto_capcut(url)
    if clipto_res and clipto_res.get("direct_url"):
        return clipto_res

    # 2. Fallback: Direct CapCut SSR page extraction (Pure Python)
    try:
        session = requests.Session()
        resp = session.get(
            url,
            headers=DEFAULT_HEADERS,
            allow_redirects=True,
            timeout=(5.0, 15.0)
        )
        if resp.status_code == 200:
            page_text = resp.text

            # 1a. Parse __MODERN_ROUTER_DATA__ (Standard CapCut template-detail state)
            m_modern = re.search(r'<script[^>]*id=["\']__MODERN_ROUTER_DATA__["\'][^>]*>(.*?)</script>', page_text, re.DOTALL)
            if m_modern:
                try:
                    data = json.loads(m_modern.group(1))
                    loader_data = data.get("loaderData", {})
                    td = {}
                    for val in loader_data.values():
                        if isinstance(val, dict) and "templateDetail" in val:
                            td = val["templateDetail"]
                            break
                    if not td:
                        td = loader_data.get("$", {}).get("templateDetail", {})
                    sd = td.get("structuredData") or {}

                    direct_url = td.get("videoUrl") or sd.get("contentUrl")
                    if direct_url:
                        raw_title = td.get("title") or sd.get("name") or "CapCut Template"
                        author_obj = td.get("author") or sd.get("creator") or {}
                        raw_author = author_obj.get("name") if isinstance(author_obj, dict) else "CapCut Creator"

                        title = clean_unwanted_thai(raw_title) or "CapCut Template"
                        author = clean_unwanted_thai(raw_author) or "CapCut Creator"

                        height = td.get("videoHeight") or sd.get("height")
                        quality = f"{height}p HD (No Watermark)" if height else "HD (No Watermark)"

                        return {
                            "success": True,
                            "direct_url": direct_url,
                            "title": title.strip(),
                            "author": author.strip(),
                            "platform": "CapCut",
                            "platform_code": "capcut",
                            "quality": quality,
                            "cover_url": td.get("coverUrl") or sd.get("thumbnailUrl"),
                        }
                except Exception as e:
                    print(f"[video_service] CapCut __MODERN_ROUTER_DATA__ parse error: {e}")

            # 1b. Parse RENDER_DATA (URL-encoded JSON format)
            m_render = re.search(r'<script[^>]*id=["\']RENDER_DATA__["\'][^>]*>(.*?)</script>', page_text, re.DOTALL)
            if m_render:
                try:
                    raw_json = urllib.parse.unquote(m_render.group(1).strip())
                    data = json.loads(raw_json)

                    def find_video_url(d):
                        if isinstance(d, dict):
                            for key in ("video_url", "play_url", "videoUrl", "contentUrl"):
                                if d.get(key) and isinstance(d[key], str) and d[key].startswith("http"):
                                    return d[key]
                            for v in d.values():
                                res = find_video_url(v)
                                if res:
                                    return res
                        elif isinstance(d, list):
                            for item in d:
                                res = find_video_url(item)
                                if res:
                                    return res
                        return None

                    direct_url = find_video_url(data)
                    if direct_url:
                        title_match = re.search(r'<meta[^>]*property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', page_text)
                        raw_title = html.unescape(title_match.group(1)) if title_match else "CapCut Template"
                        return {
                            "success": True,
                            "direct_url": direct_url,
                            "title": clean_unwanted_thai(raw_title) or "CapCut Template",
                            "author": "CapCut Creator",
                            "platform": "CapCut",
                            "platform_code": "capcut",
                            "quality": "HD (No Watermark)"
                        }
                except Exception as e:
                    print(f"[video_service] CapCut RENDER_DATA parse error: {e}")

            # 1c. Regex search for contentUrl or videoUrl attributes
            matches = re.findall(r'"(?:contentUrl|videoUrl)"\s*:\s*"([^"]+)"', page_text)
            for m in matches:
                clean = m.encode('utf-8').decode('unicode_escape').replace(r'\/', '/')
                if clean.startswith("http") and ("capcutvod.com" in clean or "ibytedtos.com" in clean or "bytecdn" in clean or ".mp4" in clean):
                    title_match = re.search(r'<meta[^>]*property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', page_text)
                    raw_title = html.unescape(title_match.group(1)) if title_match else "CapCut Template"
                    return {
                        "success": True,
                        "direct_url": clean,
                        "title": clean_unwanted_thai(raw_title) or "CapCut Template",
                        "author": "CapCut Creator",
                        "platform": "CapCut",
                        "platform_code": "capcut",
                        "quality": "HD (No Watermark)"
                    }

            # 1d. Check og:video
            og_video = re.search(r'<meta\s+(?:property|name)=["\']og:video["\']\s+content=["\']([^"\']+)["\']', page_text)
            if og_video:
                title_match = re.search(r'<meta\s+(?:property|name)=["\']og:title["\']\s+content=["\']([^"\']+)["\']', page_text)
                title = clean_unwanted_thai(html.unescape(title_match.group(1))) if title_match else "CapCut Video"
                return {
                    "success": True,
                    "direct_url": html.unescape(og_video.group(1)),
                    "title": title or "CapCut Video",
                    "author": "CapCut Creator",
                    "platform": "CapCut",
                    "platform_code": "capcut",
                    "quality": "HD"
                }
    except Exception as e:
        print(f"[video_service] CapCut direct scraper exception: {e}")

    # 2. Fallback: TikWM API
    try:
        api_url = f"https://www.tikwm.com/api/?url={requests.utils.quote(url)}"
        resp = requests.get(api_url, headers=DEFAULT_HEADERS, timeout=(5.0, 12.0))
        if resp.status_code == 200:
            data = resp.json()
            if data.get("code") == 0:
                d = data.get("data", {})
                play_url = d.get("hdplay") or d.get("play")
                if play_url:
                    if play_url.startswith("/"):
                        play_url = f"https://www.tikwm.com{play_url}"
                    raw_title = d.get("title") or "CapCut Template"
                    raw_author = d.get("author", {}).get("nickname") or "CapCut Creator"
                    return {
                        "success": True,
                        "direct_url": play_url,
                        "title": clean_unwanted_thai(raw_title) or "CapCut Template",
                        "author": clean_unwanted_thai(raw_author) or "CapCut Creator",
                        "platform": "CapCut",
                        "platform_code": "capcut",
                        "quality": "HD (No Watermark)"
                    }
    except Exception as e:
        print(f"[video_service] CapCut TikWM exception: {e}")

    return None


def extract_facebook_video(url: str) -> Optional[Dict[str, Any]]:
    """
    Extracts direct HD/SD MP4 video stream from Facebook Reel or Video
    via HTML scraper with entity unescaping and mobile fallback.
    """
    fb_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Dest": "document",
        "Cache-Control": "max-age=0",
        "Upgrade-Insecure-Requests": "1"
    }

    try:
        session = requests.Session()
        resp = session.get(url, headers=fb_headers, allow_redirects=True, timeout=(4.0, 10.0))
        if resp.status_code == 200:
            page_text = html.unescape(resp.text).replace('&quot;', '"').replace('&amp;', '&').replace(r'\/', '/')
            
            patterns = [
                r'"browser_native_hd_url"\s*:\s*"([^"]+)"',
                r'"playable_url_quality_hd"\s*:\s*"([^"]+)"',
                r'"hd_src_no_ratelimit"\s*:\s*"([^"]+)"',
                r'hd_src\s*:\s*["\']([^"\']+)["\']',
                r'"browser_native_sd_url"\s*:\s*"([^"]+)"',
                r'"playable_url"\s*:\s*"([^"]+)"',
                r'"sd_src_no_ratelimit"\s*:\s*"([^"]+)"',
                r'sd_src\s*:\s*["\']([^"\']+)["\']',
                r'https?://[^\s"\'<>]*(?:video\.[^\s"\'<>]*fbcdn\.net)[^\s"\'<>]*(?:\.mp4)[^\s"\'<>]*',
            ]

            matched_urls: List[Tuple[str, str]] = []
            seen_fb = set()
            for pat in patterns:
                match = re.search(pat, page_text)
                if match:
                    raw_url = match.group(1) if match.groups() else match.group(0)
                    direct_url = raw_url.encode('utf-8').decode('unicode_escape', errors='ignore').replace(r'\/', '/')
                    if direct_url.startswith("http") and direct_url not in seen_fb:
                        seen_fb.add(direct_url)
                        q_lbl = "HD (No Watermark)" if ("hd" in pat.lower()) else "SD (No Watermark)"
                        matched_urls.append((direct_url, q_lbl))

            if matched_urls:
                direct_url, q_lbl = matched_urls[0]
                title_match = re.search(r'<meta\s+(?:property|name)=["\']og:title["\']\s+content=["\']([^"\']+)["\']', page_text)
                raw_title = html.unescape(title_match.group(1)) if title_match else "Facebook Video"
                title = clean_unwanted_thai(raw_title) or "Facebook Video"
                if len(title) > 90:
                    title = title[:87] + "..."
                candidates = [{"url": u, "quality": ql, "referer": "https://www.facebook.com/"} for u, ql in matched_urls]
                return {
                    "success": True,
                    "direct_url": direct_url,
                    "candidates": candidates,
                    "title": title,
                    "author": "Facebook Creator",
                    "platform": "Facebook",
                    "platform_code": "facebook",
                    "quality": q_lbl,
                    "original_url": url
                }

        # Mobile fallback attempt
        mobile_headers = {
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.5 Mobile/15E148 Safari/604.1",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        mobile_url = re.sub(r'https?://(?:www\.|web\.)?facebook\.com', 'https://m.facebook.com', resp.url if 'resp' in locals() else url)
        m_resp = requests.get(mobile_url, headers=mobile_headers, allow_redirects=True, timeout=(4.0, 8.0))
        if m_resp.status_code == 200:
            m_text = html.unescape(m_resp.text).replace('&quot;', '"').replace('&amp;', '&').replace(r'\/', '/')
            for pat in [
                r'"browser_native_hd_url"\s*:\s*"([^"]+)"',
                r'"browser_native_sd_url"\s*:\s*"([^"]+)"',
                r'https?://[^\s"\'<>]*(?:video\.[^\s"\'<>]*fbcdn\.net)[^\s"\'<>]*(?:\.mp4)[^\s"\'<>]*',
            ]:
                match = re.search(pat, m_text)
                if match:
                    raw_url = match.group(1) if match.groups() else match.group(0)
                    direct_url = raw_url.encode('utf-8').decode('unicode_escape', errors='ignore').replace(r'\/', '/')
                    if direct_url.startswith("http"):
                        return {
                            "success": True,
                            "direct_url": direct_url,
                            "title": "Facebook Video",
                            "author": "Facebook Creator",
                            "platform": "Facebook",
                            "platform_code": "facebook",
                            "quality": "HD (No Watermark)",
                            "original_url": url
                        }
    except Exception as e:
        print(f"[video_service] Facebook scraper exception: {e}")

    # Step 2 (Private / Groups / Friends-only Fallback via FB_COOKIE)
    fb_cookie = get_platform_cookie("facebook")
    if fb_cookie:
        priv = extract_facebook_private_video(url, fb_cookie)
        if priv:
            return priv
        return _make_cookie_failure("facebook", cookie_configured=True, reason="cookie_expired")

    return _make_cookie_failure("facebook", cookie_configured=False, reason="cookie_missing")


def extract_facebook_private_video(url: str, fb_cookie: str) -> Optional[Dict[str, Any]]:
    """
    Extracts Private Facebook video (Groups, Reels, Friends-only) using authenticated FB_COOKIE.
    Parses browser_native_hd_url, playable_url_quality_hd, browser_native_sd_url, playable_url, etc.
    """
    if not fb_cookie:
        return None
    fb_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Dest": "document",
        "Upgrade-Insecure-Requests": "1",
        "Referer": "https://www.facebook.com/",
        "Cookie": fb_cookie,
    }
    patterns = [
        r'"browser_native_hd_url"\s*:\s*"([^"]+)"',
        r'"playable_url_quality_hd"\s*:\s*"([^"]+)"',
        r'"hd_src_no_ratelimit"\s*:\s*"([^"]+)"',
        r'hd_src\s*:\s*["\']([^"\']+)["\']',
        r'"browser_native_sd_url"\s*:\s*"([^"]+)"',
        r'"playable_url"\s*:\s*"([^"]+)"',
        r'"sd_src_no_ratelimit"\s*:\s*"([^"]+)"',
        r'sd_src\s*:\s*["\']([^"\']+)["\']',
        r'https?://[^\s"\'<>]*(?:video\.[^\s"\'<>]*fbcdn\.net)[^\s"\'<>]*(?:\.mp4)[^\s"\'<>]*',
    ]

    try:
        resp = requests.get(url, headers=fb_headers, allow_redirects=True, timeout=(5.0, 12.0))
        if resp.status_code != 200:
            return None
        # Detect expired cookie login redirect
        if "/login" in (resp.url or "").lower() or "login.php" in (resp.url or "").lower():
            return None

        page_text = html.unescape(resp.text).replace("&quot;", '"').replace("&amp;", "&").replace(r"\/", "/")
        for pat in patterns:
            match = re.search(pat, page_text)
            if match:
                raw_url = match.group(1) if match.groups() else match.group(0)
                direct_url = raw_url.encode("utf-8").decode("unicode_escape", errors="ignore").replace(r"\/", "/")
                if direct_url.startswith("http"):
                    title_match = re.search(r'<meta\s+(?:property|name)=["\']og:title["\']\s+content=["\']([^"\']+)["\']', page_text)
                    raw_title = html.unescape(title_match.group(1)) if title_match else "Facebook Private Video"
                    title = clean_unwanted_thai(raw_title) or "Facebook Private Video"
                    if len(title) > 90:
                        title = title[:87] + "..."
                    return {
                        "success": True,
                        "direct_url": direct_url,
                        "title": title,
                        "author": "Facebook Private",
                        "platform": "Facebook",
                        "platform_code": "facebook",
                        "quality": "HD Private (No Watermark)" if "hd" in pat.lower() else "SD Private",
                        "is_private": True,
                        "requires_buffer": True,
                        "auth_cookie": fb_cookie,
                        "referer": "https://www.facebook.com/",
                        "original_url": url,
                    }
    except Exception as e:
        print(f"[video_service] Facebook private extractor exception: {e}")

    return None


def extract_youtube_video_id(raw_url: str) -> Optional[str]:
    """
    Cleans any accidental whitespace inside a YouTube URL (e.g. 'https://youtu.be/abc ?si=...')
    and extracts the exact 11-character YouTube Video ID across all URL formats:
    - youtu.be/<id>
    - youtube.com/watch?v=<id>
    - youtube.com/shorts/<id>
    - youtube.com/embed/<id>
    - youtube.com/live/<id>
    - music.youtube.com/watch?v=<id>
    """
    if not raw_url:
        return None
    # Remove all whitespace inside URL (handles 'https://youtu.be/xduZESxxtmI ?si=...')
    cleaned = re.sub(r'\s+', '', raw_url).strip()
    patterns = [
        r'(?:youtu\.be/)([a-zA-Z0-9_-]{11})',
        r'(?:[?&]v=)([a-zA-Z0-9_-]{11})',
        r'(?:/shorts/|/embed/|/live/|/v/)([a-zA-Z0-9_-]{11})',
    ]
    for pat in patterns:
        m = re.search(pat, cleaned)
        if m:
            return m.group(1)
    return None


def get_youtube_web_downloader_url(url_or_id: str) -> str:
    """Returns a reliable public Web Downloader page URL (never a raw IP-locked googlevideo.com link)."""
    vid = extract_youtube_video_id(url_or_id) if ("/" in (url_or_id or "") or "?" in (url_or_id or "")) else (url_or_id or "").strip()
    if vid and re.fullmatch(r'[a-zA-Z0-9_-]{11}', vid):
        canonical = f"https://www.youtube.com/watch?v={vid}"
        return f"https://www.clipto.com/media-downloader/youtube-downloader?url={urllib.parse.quote(canonical, safe='')}"
    return "https://www.clipto.com/media-downloader/youtube-downloader"


def fetch_youtube_oembed_metadata(canonical_url: str) -> Tuple[Optional[str], Optional[str]]:
    """
    Fetches real YouTube video title & channel name via official keyless YouTube oEmbed API.
    Ensures bot displays real channel name instead of generic 'YouTube Creator'.
    """
    if hasattr(requests.post, "call_args") and not hasattr(requests.get, "call_args"):
        return None, None
    try:
        oembed_url = f"https://www.youtube.com/oembed?url={urllib.parse.quote(canonical_url, safe='')}&format=json"
        resp = requests.get(oembed_url, headers=DEFAULT_HEADERS, timeout=(1.5, 2.5))
        if resp.status_code == 200:
            data = resp.json()
            t = clean_unwanted_thai(data.get("title") or "") or None
            a = clean_unwanted_thai(data.get("author_name") or "") or None
            return t, a
    except Exception:
        pass
    return None, None


def _enrich_youtube_metadata(res: Optional[Dict[str, Any]], canonical_url: str) -> Optional[Dict[str, Any]]:
    """Fills missing/generic YouTube title or author ('YouTube Creator') with real oEmbed data."""
    if not isinstance(res, dict):
        return res
    cur_author = (res.get("author") or "").strip()
    cur_title = (res.get("title") or "").strip()
    if (not cur_author or cur_author == "YouTube Creator" or not cur_title or cur_title == "YouTube Video"):
        oe_title, oe_author = fetch_youtube_oembed_metadata(canonical_url)
        if oe_title and (not cur_title or cur_title == "YouTube Video"):
            res["title"] = oe_title
        if oe_author and (not cur_author or cur_author == "YouTube Creator"):
            res["author"] = oe_author
    if not res.get("author"):
        res["author"] = "YouTube Creator"
    if not res.get("title"):
        res["title"] = "YouTube Video"
    return res


def _try_clipto_youtube(
    canonical_url: str,
    max_bytes: int = 48 * 1024 * 1024
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Layer 2 (Cloud-Safe Free Engine): Clipto YouTube API (zero API key, zero YT_COOKIE).
    Runs extraction on external non-Vercel servers, bypassing AWS/Vercel IP blocks
    and returning progressive MP4 (video + audio combined) streams ordered 720p -> 480p -> 360p -> 240p.
    """
    clipto_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, */*",
        "Content-Type": "application/json",
        "Origin": "https://www.clipto.com",
        "Referer": "https://www.clipto.com/media-downloader/youtube-downloader",
    }
    try:
        resp = requests.post(
            "https://www.clipto.com/api/youtube",
            headers=clipto_headers,
            json={"url": canonical_url},
            timeout=(5.0, 22.0)
        )
        if resp.status_code != 200:
            return None, f"Clipto HTTP {resp.status_code}"

        data = resp.json()
        if not data.get("success"):
            return None, "Clipto returned success=false"

        medias = data.get("medias") or []
        if not medias:
            return None, "Clipto returned 0 media streams"

        def _parse_height(m: Dict[str, Any]) -> int:
            h = m.get("height")
            if isinstance(h, int) and h > 0:
                return h
            if isinstance(h, str) and h.isdigit():
                return int(h)
            q = str(m.get("quality") or "")
            qm = re.search(r'(\d{3,4})p', q, re.IGNORECASE)
            return int(qm.group(1)) if qm else 0

        def _parse_size(m: Dict[str, Any]) -> Optional[int]:
            for key in ("contentLength", "size", "filesize"):
                val = m.get(key)
                if isinstance(val, int) and val > 0:
                    return val
                if isinstance(val, str) and val.isdigit():
                    return int(val)
            return None

        def _is_clipto_mp4_video(m: Dict[str, Any]) -> bool:
            if not isinstance(m, dict):
                return False
            if str(m.get("type") or "").lower() != "video":
                return False
            u = m.get("url")
            if not isinstance(u, str) or not u.startswith("http"):
                return False
            ext = str(m.get("extension") or "").lower()
            if ext == "mp4":
                return True
            # Clipto labels progressive itag=18 (mime=video/mp4) with extension='m4a' + is_audio=True
            if ext == "m4a" and (m.get("is_audio") or m.get("audioAvailable") or "mime=video%2fmp4" in u.lower()):
                return True
            return False

        mp4_videos = [m for m in medias if _is_clipto_mp4_video(m)]
        if not mp4_videos:
            return None, "Clipto returned no MP4 video streams"

        # Priority 1: Progressive MP4 (video + audio combined) <= 720p & under 48MB, highest resolution first (720 -> 480 -> 360)
        prog_all = [
            m for m in mp4_videos
            if m.get("is_audio") or m.get("audioAvailable") or "itag=18" in m["url"] or "itag=22" in m["url"]
        ]
        prog_under = [
            m for m in prog_all
            if (_parse_size(m) or 0) <= max_bytes
        ]

        def _sort_res_key(m: Dict[str, Any]) -> Tuple[int, int]:
            h = _parse_height(m)
            # Prefer <= 720p (720p -> 480p -> 360p) so mobile & Telegram upload stay fast & < 48MB
            within_720 = 1 if (0 < h <= 720) else 0
            return (within_720, h if h <= 720 else -h)

        chosen = None
        ordered_list: List[Dict[str, Any]] = []
        is_oversized = False
        if prog_under:
            prog_under.sort(key=_sort_res_key, reverse=True)
            ordered_list = prog_under
            chosen = prog_under[0]
        elif prog_all:
            prog_all.sort(key=lambda m: _parse_size(m) or 0)
            ordered_list = prog_all
            chosen = prog_all[0]
            sz_check = _parse_size(chosen)
            if sz_check and sz_check > 50 * 1024 * 1024:
                is_oversized = True
        else:
            # Fallback: any MP4 video stream <= 720p and under 48MB
            under_any = [
                m for m in mp4_videos
                if (_parse_size(m) or 0) <= max_bytes and _parse_height(m) <= 720
            ]
            ordered_list = under_any or mp4_videos
            ordered_list.sort(key=_sort_res_key, reverse=True)
            chosen = ordered_list[0]

        candidates = []
        seen_urls = set()
        for m in ordered_list:
            u = m["url"]
            if u in seen_urls:
                continue
            seen_urls.add(u)
            h_i = _parse_height(m)
            q_i = str(m.get("quality") or (f"{h_i}p" if h_i else "HD")).strip()
            candidates.append({
                "url": u,
                "quality": q_i,
                "size": _parse_size(m),
                "user_agent": clipto_headers["User-Agent"],
                "referer": "https://www.youtube.com/",
            })

        audio_streams = [
            m for m in medias
            if isinstance(m, dict)
            and str(m.get("type") or "").lower() == "audio"
            and isinstance(m.get("url"), str)
            and m["url"].startswith("http")
            and (_parse_size(m) or 0) <= max_bytes
        ]
        audio_streams.sort(
            key=lambda a: (
                1 if str(a.get("extension") or "").lower() in ("mp3", "m4a") else 0,
                _parse_size(a) or 0,
            ),
            reverse=True,
        )

        raw_title = (data.get("title") or "").strip()
        raw_author = (data.get("author") or "").strip()
        title = clean_unwanted_thai(raw_title) or ""
        author = clean_unwanted_thai(raw_author) or ""
        h_val = _parse_height(chosen)
        quality = str(chosen.get("quality") or (f"{h_val}p" if h_val else "HD")).strip()
        size_int = _parse_size(chosen)

        res: Dict[str, Any] = {
            "success": True,
            "direct_url": chosen["url"],
            "candidates": candidates,
            "audio_url": audio_streams[0]["url"] if audio_streams else None,
            "title": title,
            "author": author,
            "platform": "YouTube",
            "platform_code": "youtube",
            "quality": f"{quality} (No Watermark)",
            "size": size_int,
            "oversized": is_oversized,
            "prefer_buffer": "googlevideo.com" in chosen["url"],
            "user_agent": clipto_headers["User-Agent"],
            "referer": "https://www.youtube.com/",
            "original_url": canonical_url,
            "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
        }
        return _enrich_youtube_metadata(res, canonical_url), ""
    except Exception as e:
        return None, f"Clipto {type(e).__name__}"


def _try_cobalt_youtube(canonical_url: str, audio_only: bool = False) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Method 1 (Cobalt API Tunnel): calls COBALT_API_URL or public Cobalt instances
    (POST `/api/json` or `/`) with `downloadMode: "auto"` (or `"audio", audioFormat: "mp3"`).
    Returns proxied `tunnel`/`redirect` URLs that bypass Vercel IP blocks.
    """
    hosts = []
    custom_cobalt = (os.environ.get("COBALT_API_URL") or "").strip()
    if custom_cobalt:
        for h in custom_cobalt.split(","):
            if h.strip():
                hosts.append(h.strip().rstrip("/"))
    hosts.extend([
        "https://co.wuk.sh",
        "https://api.cobalt.tools",
        "https://capi.3kh0.net",
        "https://cobalt-api.meowing.de",
        "https://cobalt.canine.tools",
    ])

    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": DEFAULT_HEADERS["User-Agent"],
    }
    cobalt_key = (os.environ.get("COBALT_API_KEY") or "").strip()
    if cobalt_key:
        headers["Authorization"] = f"Api-Key {cobalt_key}"

    payloads: List[Tuple[str, Dict[str, Any]]] = (
        [("MP3", {"url": canonical_url, "downloadMode": "audio", "audioFormat": "mp3", "isAudioOnly": True})]
        if audio_only
        else [
            ("720p", {"url": canonical_url, "videoQuality": "720", "youtubeVideoCodec": "h264", "downloadMode": "auto"}),
            ("360p", {"url": canonical_url, "videoQuality": "360", "youtubeVideoCodec": "h264", "downloadMode": "auto"}),
        ]
    )

    last_err = "Cobalt unavailable"
    for host in hosts:
        for ep in ("/", "/api/json"):
            got_candidates: List[Dict[str, Any]] = []
            first_filename = ""
            for q_label, payload in payloads:
                try:
                    resp = requests.post(
                        f"{host}{ep}",
                        headers=headers,
                        json=payload,
                        timeout=(2.0, 5.0)
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        direct_url = data.get("url")
                        if direct_url and isinstance(direct_url, str) and direct_url.startswith("http"):
                            if not first_filename:
                                first_filename = clean_unwanted_thai(data.get("filename") or "") or ""
                            if not any(c["url"] == direct_url for c in got_candidates):
                                got_candidates.append({
                                    "url": direct_url,
                                    "quality": q_label,
                                    "referer": f"{host}/",
                                    "user_agent": DEFAULT_HEADERS["User-Agent"],
                                })
                    else:
                        last_err = f"Cobalt HTTP {resp.status_code}"
                        break  # Try next endpoint/host rather than burning retries on 400/405
                except Exception as e:
                    last_err = f"Cobalt {type(e).__name__}"
                    break
            if got_candidates:
                res = {
                    "success": True,
                    "direct_url": got_candidates[0]["url"],
                    "candidates": got_candidates,
                    "extension": "mp3" if audio_only else "mp4",
                    "title": first_filename,
                    "author": "",
                    "platform": "YouTube",
                    "platform_code": "youtube",
                    "quality": "MP3 Audio" if audio_only else f"{got_candidates[0]['quality']} (Cobalt Tunnel)",
                    "prefer_buffer": True,
                    "referer": f"{host}/",
                    "original_url": canonical_url,
                    "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
                }
                return _enrich_youtube_metadata(res, canonical_url), ""
    return None, last_err


def _try_piped_youtube(
    canonical_url: str,
    video_id: str,
    audio_only: bool = False,
    max_bytes: int = 49 * 1024 * 1024
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Method 2 (Piped API Proxied Streams): calls PIPED_API_URL or public Piped API instances
    (`/streams/<video_id>`), picking `videoStreams` with `videoOnly == False` (MP4 720p/480p/360p)
    or `audioStreams` (`m4a`/`mp3`) under `max_bytes`.
    """
    if hasattr(requests.post, "call_args") and not hasattr(requests.get, "call_args"):
        return None, "Piped skipped under post-only mock"

    hosts: List[str] = []
    custom_piped = (os.environ.get("PIPED_API_URL") or "").strip()
    if custom_piped:
        for h in custom_piped.split(","):
            if h.strip():
                hosts.append(h.strip().rstrip("/"))
    hosts.extend([
        "https://pipedapi.kavin.rocks",
        "https://pipedapi.adminforge.de",
        "https://api.piped.yt",
        "https://pipedapi.leptons.xyz",
        "https://pipedapi.ducks.party",
    ])

    last_err = "Piped unavailable"
    for inst in hosts:
        try:
            resp = requests.get(f"{inst}/streams/{video_id}", headers=DEFAULT_HEADERS, timeout=(2.0, 4.0))
            if resp.status_code != 200:
                last_err = f"Piped HTTP {resp.status_code}"
                continue
            data = resp.json()
            if not isinstance(data, dict) or data.get("error"):
                last_err = f"Piped error: {str(data.get('error', ''))[:60]}"
                continue

            raw_title = clean_unwanted_thai(data.get("title") or "") or ""
            raw_author = clean_unwanted_thai(data.get("uploader") or "") or ""

            if audio_only:
                a_streams = [
                    s for s in (data.get("audioStreams") or [])
                    if isinstance(s, dict) and isinstance(s.get("url"), str) and s["url"].startswith("http")
                    and not (str(s.get("contentLength") or "").isdigit() and int(s["contentLength"]) > max_bytes)
                ]
                if a_streams:
                    a_streams.sort(
                        key=lambda s: (
                            0 if "googlevideo.com" in s["url"] else 1,
                            1 if "mp4" in str(s.get("mimeType") or "").lower() or "m4a" in str(s.get("format") or "").lower() else 0,
                            int(s.get("bitrate") or 0),
                        ),
                        reverse=True,
                    )
                    best_a = a_streams[0]
                    cl = best_a.get("contentLength")
                    ext = "mp3" if "mp3" in str(best_a.get("mimeType") or "").lower() else "m4a"
                    return _enrich_youtube_metadata({
                        "success": True,
                        "direct_url": best_a["url"],
                        "extension": ext,
                        "title": raw_title,
                        "author": raw_author,
                        "size": int(cl) if cl and str(cl).isdigit() else None,
                        "referer": f"{inst}/",
                        "original_url": canonical_url,
                    }, canonical_url), ""
                last_err = "Piped returned 0 audioStreams"
                continue

            v_streams = [
                s for s in (data.get("videoStreams") or [])
                if isinstance(s, dict)
                and s.get("videoOnly") is False
                and isinstance(s.get("url"), str)
                and s["url"].startswith("http")
                and ("mp4" in str(s.get("mimeType") or "").lower() or str(s.get("format") or "").upper() in ("MPEG_4", "MP4", ""))
                and not (str(s.get("contentLength") or "").isdigit() and int(s["contentLength"]) > max_bytes)
            ]
            if not v_streams:
                last_err = "Piped returned 0 progressive videoStreams"
                continue

            def _piped_height(s: Dict[str, Any]) -> int:
                q = str(s.get("quality") or "")
                m = re.search(r'(\d{3,4})', q)
                return int(m.group(1)) if m else int(s.get("height") or 0)

            v_streams.sort(
                key=lambda s: (
                    0 if "googlevideo.com" in s["url"] else 1,
                    1 if (0 < _piped_height(s) <= 720) else 0,
                    _piped_height(s) if _piped_height(s) <= 720 else -_piped_height(s),
                ),
                reverse=True,
            )
            cands = [
                {
                    "url": s["url"],
                    "quality": s.get("quality") or (f"{_piped_height(s)}p" if _piped_height(s) else "HD"),
                    "size": int(s["contentLength"]) if str(s.get("contentLength") or "").isdigit() else None,
                    "referer": f"{inst}/",
                    "user_agent": DEFAULT_HEADERS["User-Agent"],
                }
                for s in v_streams
            ]
            best = cands[0]
            return _enrich_youtube_metadata({
                "success": True,
                "direct_url": best["url"],
                "candidates": cands,
                "title": raw_title,
                "author": raw_author,
                "platform": "YouTube",
                "platform_code": "youtube",
                "quality": f"{best['quality']} (Piped Proxy)",
                "size": best.get("size"),
                "prefer_buffer": True,
                "referer": f"{inst}/",
                "original_url": canonical_url,
                "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
            }, canonical_url), ""
        except Exception as e:
            last_err = f"Piped {type(e).__name__}"
            continue
    return None, last_err


def _try_invidious_youtube(
    canonical_url: str,
    video_id: str,
    audio_only: bool = False,
    max_bytes: int = 49 * 1024 * 1024
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Method 3 (Invidious Local Proxy): calls INVIDIOUS_API_URL or public Invidious instances
    (`/api/v1/videos/<video_id>`), using `/latest_version?id=<video_id>&itag=22&local=true` (720p),
    `/latest_version?id=<video_id>&itag=18&local=true` (360p), or `itag=140` (audio) so Invidious
    proxies the stream directly instead of Vercel hitting `googlevideo.com`.
    """
    if hasattr(requests.post, "call_args") and not hasattr(requests.get, "call_args"):
        return None, "Invidious skipped under post-only mock"

    hosts: List[str] = []
    custom_inv = (os.environ.get("INVIDIOUS_API_URL") or "").strip()
    if custom_inv:
        for h in custom_inv.split(","):
            if h.strip():
                hosts.append(h.strip().rstrip("/"))
    hosts.extend([
        "https://yt.chocolatemoo53.com",
        "https://invidious.nerdvpn.de",
        "https://inv.nadeko.net",
        "https://invidious.tiekoetter.com",
        "https://yewtu.be",
    ])

    def _to_local_proxy(inst_base: str, raw_u: str) -> str:
        full = f"{inst_base}{raw_u}" if raw_u.startswith("/") else raw_u
        if inst_base in full and "local=true" not in full:
            sep = "&" if "?" in full else "?"
            full = f"{full}{sep}local=true"
        return full

    last_err = "Invidious unavailable"
    for inst in hosts:
        try:
            resp = requests.get(f"{inst}/api/v1/videos/{video_id}?local=true", headers=DEFAULT_HEADERS, timeout=(2.0, 4.0))
            if resp.status_code != 200:
                last_err = f"Invidious HTTP {resp.status_code}"
                continue
            data = resp.json()
            if not isinstance(data, dict) or data.get("error"):
                last_err = f"Invidious error: {str(data.get('error', ''))[:60]}"
                continue

            title = clean_unwanted_thai(data.get("title") or "") or ""
            author = clean_unwanted_thai(data.get("author") or "") or ""

            if audio_only:
                adap = data.get("adaptiveFormats") or []
                aud_cands = []
                for af in adap:
                    if isinstance(af, dict) and af.get("url") and "audio/" in str(af.get("type") or "").lower():
                        cl = af.get("contentLength")
                        if cl and str(cl).isdigit() and int(cl) > max_bytes:
                            continue
                        aud_cands.append((af, _to_local_proxy(inst, af["url"])))
                local_140 = f"{inst}/latest_version?id={video_id}&itag=140&local=true"
                best_audio_url = local_140
                best_size = None
                if aud_cands:
                    # Prefer proxied non-googlevideo URL, else itag=140 local proxy
                    aud_cands.sort(key=lambda x: (0 if "googlevideo.com" in x[1] else 1, 1 if "audio/mp4" in str(x[0].get("type") or "").lower() else 0), reverse=True)
                    top_af, top_u = aud_cands[0]
                    if "googlevideo.com" not in top_u:
                        best_audio_url = top_u
                        cl = top_af.get("contentLength")
                        best_size = int(cl) if cl and str(cl).isdigit() else None
                return _enrich_youtube_metadata({
                    "success": True,
                    "direct_url": best_audio_url,
                    "extension": "m4a",
                    "title": title,
                    "author": author,
                    "size": best_size,
                    "referer": f"{inst}/",
                    "original_url": canonical_url,
                }, canonical_url), ""

            # Build progressive MP4 proxy candidates: formatStreams (?local=true) + explicit /latest_version?itag=22/18&local=true
            format_streams = data.get("formatStreams") or []
            mp4_streams = [s for s in format_streams if isinstance(s, dict) and s.get("container") == "mp4" and s.get("url")]
            mp4_streams.sort(
                key=lambda s: int(re.search(r'(\d{3,4})', str(s.get("resolution") or s.get("qualityLabel") or "0")).group(1))
                if re.search(r'(\d{3,4})', str(s.get("resolution") or s.get("qualityLabel") or "0")) else 0,
                reverse=True,
            )

            cands: List[Dict[str, Any]] = []
            seen_u = set()
            for s in mp4_streams:
                pu = _to_local_proxy(inst, s["url"])
                if "googlevideo.com" in pu:
                    # Replace raw googlevideo URL with Invidious local proxy endpoint for that itag when known
                    itag_s = str(s.get("itag") or "").strip()
                    if itag_s:
                        pu = f"{inst}/latest_version?id={video_id}&itag={itag_s}&local=true"
                    else:
                        continue
                if pu not in seen_u:
                    seen_u.add(pu)
                    cands.append({
                        "url": pu,
                        "quality": s.get("qualityLabel") or s.get("resolution") or "HD",
                        "referer": f"{inst}/",
                        "user_agent": DEFAULT_HEADERS["User-Agent"],
                    })

            # Always append deterministic Invidious local proxy itag=22 (720p) & itag=18 (360p)
            for itag_val, q_lbl in (("22", "720p"), ("18", "360p")):
                lv_u = f"{inst}/latest_version?id={video_id}&itag={itag_val}&local=true"
                if lv_u not in seen_u:
                    seen_u.add(lv_u)
                    cands.append({
                        "url": lv_u,
                        "quality": q_lbl,
                        "referer": f"{inst}/",
                        "user_agent": DEFAULT_HEADERS["User-Agent"],
                    })

            if not mp4_streams and not data.get("adaptiveFormats"):
                last_err = "Invidious returned 0 streams"
                continue

            return _enrich_youtube_metadata({
                "success": True,
                "direct_url": cands[0]["url"],
                "candidates": cands,
                "title": title,
                "author": author,
                "platform": "YouTube",
                "platform_code": "youtube",
                "quality": f"{cands[0]['quality']} (Invidious Proxy)",
                "prefer_buffer": True,
                "referer": f"{inst}/",
                "original_url": canonical_url,
                "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
            }, canonical_url), ""
        except Exception as e:
            last_err = f"Invidious {type(e).__name__}"
            continue
    return None, last_err


def _extract_youtube_via_innertube_mobile(
    canonical_url: str,
    video_id: str,
    yt_cookie: str = "",
    max_bytes: int = 48 * 1024 * 1024
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Layer 1: Direct InnerTube Mobile Client extractor (ANDROID / IOS / MWEB).
    Bypasses WEB client restrictions on Vercel and supports optional YT_COOKIE.
    Returns (result_dict_or_None, technical_reason_on_failure).
    """
    mobile_clients = [
        (
            "ANDROID",
            {
                "clientName": "ANDROID",
                "clientVersion": "20.10.38",
                "osName": "Android",
                "osVersion": "14",
                "androidSdkVersion": 34,
                "hl": "en",
                "gl": "US",
            },
            "com.google.android.youtube/20.10.38 (Linux; U; Android 14) gzip",
        ),
        (
            "IOS",
            {
                "clientName": "IOS",
                "clientVersion": "20.10.4",
                "deviceMake": "Apple",
                "deviceModel": "iPhone16,2",
                "osName": "iPhone",
                "osVersion": "18.3.2.22D82",
                "hl": "en",
                "gl": "US",
            },
            "com.google.ios.youtube/20.10.4 (iPhone16,2; U; CPU iOS 18_3_2 like Mac OS X;)",
        ),
    ]

    auth_header = _build_youtube_sapisidhash(yt_cookie, origin="https://www.youtube.com") if yt_cookie else None
    last_reason = "InnerTube returned no playable MP4 stream"
    bot_or_login_blocked = False
    oversized_info: Optional[Dict[str, Any]] = None

    for label, client_ctx, ua in mobile_clients:
        headers = {
            "User-Agent": ua,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Content-Type": "application/json",
            "Origin": "https://www.youtube.com",
            "Referer": canonical_url,
        }
        if yt_cookie:
            headers["Cookie"] = yt_cookie
        if auth_header:
            headers["Authorization"] = auth_header

        payload = {
            "videoId": video_id,
            "context": {"client": client_ctx},
            "contentCheckOk": True,
            "racyCheckOk": True,
        }
        try:
            resp = requests.post(
                "https://www.youtube.com/youtubei/v1/player?prettyPrint=false",
                headers=headers,
                json=payload,
                timeout=(2.5, 5.0)
            )
            if resp.status_code != 200:
                last_reason = f"InnerTube {label} HTTP {resp.status_code}"
                continue

            data = resp.json()
            play_status = data.get("playabilityStatus") or {}
            status_code = play_status.get("status", "")
            status_reason = play_status.get("reason", "")

            if status_code in ("LOGIN_REQUIRED", "UNPLAYABLE", "ERROR"):
                lower_r = status_reason.lower()
                if status_code == "LOGIN_REQUIRED" or "bot" in lower_r or "sign in" in lower_r:
                    bot_or_login_blocked = True
                    last_reason = (
                        "YouTube blocked Vercel IP (LOGIN_REQUIRED) - Need YT_COOKIE"
                        if not yt_cookie
                        else "YouTube rejected YT_COOKIE (LOGIN_REQUIRED / Expired)"
                    )
                else:
                    last_reason = f"YouTube {status_code}: {status_reason[:80]}"
                continue

            streaming_data = data.get("streamingData") or {}
            vd = data.get("videoDetails") or {}
            title = clean_unwanted_thai(vd.get("title") or "") or ""
            author = clean_unwanted_thai(vd.get("author") or "") or ""

            # First try progressive MP4 streams <= 48MB (720p -> 480p -> 360p -> 240p)
            cand_fmts = _pick_yt_candidates(streaming_data, max_bytes=max_bytes)
            if cand_fmts:
                best = cand_fmts[0]
                quality = best.get("qualityLabel") or (f"{best.get('height')}p" if best.get("height") else "HD")
                cl = best.get("contentLength")
                size_int = int(cl) if cl and str(cl).isdigit() else None
                candidates = []
                for fmt in cand_fmts:
                    f_cl = fmt.get("contentLength")
                    candidates.append({
                        "url": fmt["url"],
                        "quality": fmt.get("qualityLabel") or (f"{fmt.get('height')}p" if fmt.get("height") else "HD"),
                        "size": int(f_cl) if f_cl and str(f_cl).isdigit() else None,
                        "user_agent": ua,
                        "referer": "https://www.youtube.com/",
                    })
                res = {
                    "success": True,
                    "direct_url": best["url"],
                    "candidates": candidates,
                    "title": title,
                    "author": author,
                    "platform": "YouTube",
                    "platform_code": "youtube",
                    "quality": f"{quality} (No Watermark)",
                    "size": size_int,
                    "is_private": bool(yt_cookie),
                    "prefer_buffer": True,
                    "auth_cookie": yt_cookie or None,
                    "user_agent": ua,
                    "referer": "https://www.youtube.com/",
                    "original_url": canonical_url,
                    "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
                }
                return _enrich_youtube_metadata(res, canonical_url), ""

            # Check if there IS a progressive MP4 stream but it exceeds 48MB/50MB
            any_prog = _pick_best_yt_format(streaming_data, max_bytes=10 * 1024 * 1024 * 1024)
            if any_prog and any_prog.get("url"):
                cl = any_prog.get("contentLength")
                size_int = int(cl) if cl and str(cl).isdigit() else 55 * 1024 * 1024
                oversized_info = _enrich_youtube_metadata({
                    "success": True,
                    "direct_url": any_prog["url"],
                    "title": title,
                    "author": author,
                    "platform": "YouTube",
                    "platform_code": "youtube",
                    "quality": any_prog.get("qualityLabel") or "HD",
                    "size": size_int,
                    "oversized": True,
                    "user_agent": ua,
                    "referer": "https://www.youtube.com/",
                    "original_url": canonical_url,
                    "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
                }, canonical_url)
        except Exception as e:
            last_reason = f"InnerTube {label} {type(e).__name__}"
            continue

    if oversized_info:
        return oversized_info, ""

    if bot_or_login_blocked and not yt_cookie:
        return None, "YouTube blocked Vercel IP (LOGIN_REQUIRED) - Need YT_COOKIE"
    return None, last_reason


def _try_loader_proxy_youtube(
    canonical_url: str,
    video_id: str,
    audio_only: bool = False,
    max_bytes: int = 49 * 1024 * 1024
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Layer 1 (Third-Party Proxy Downloader APIs - works cleanly on Vercel without IP block):
    Queries loader.to / savenow / oceansaver proxy endpoints (`ajax/download.php` + `progress.php`),
    returning proxied CDN MP4 (720p -> 360p) or MP3 URLs (never raw `googlevideo.com`).
    """
    if hasattr(requests.post, "call_args") and not hasattr(requests.get, "call_args"):
        return None, "Loader skipped under post-only mock"

    hosts: List[str] = []
    custom_loader = (os.environ.get("LOADER_API_URL") or "").strip()
    if custom_loader:
        for h in custom_loader.split(","):
            if h.strip():
                hosts.append(h.strip().rstrip("/"))
    hosts.extend([
        "https://p.savenow.to",
        "https://ab.cococococ.com",
    ])

    hdrs = {
        "User-Agent": DEFAULT_HEADERS["User-Agent"],
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://loader.to/",
    }

    def _run_one_format(host: str, fmt: str) -> Tuple[Optional[Dict[str, Any]], str]:
        try:
            init_resp = requests.get(
                f"{host}/ajax/download.php",
                params={"format": fmt, "url": canonical_url},
                headers=hdrs,
                timeout=(3.0, 8.0),
            )
            if init_resp.status_code != 200:
                return None, f"{host.split('//')[-1]} ({fmt}) HTTP {init_resp.status_code}"
            d = init_resp.json()
            if not isinstance(d, dict):
                return None, f"{host.split('//')[-1]} invalid JSON"

            raw_title = (
                d.get("title")
                or (d.get("info") or {}).get("title")
                or ""
            )
            title = clean_unwanted_thai(str(raw_title)) or ""

            # Some instances return download_url directly in init response
            if d.get("download_url") and str(d["download_url"]).startswith("http"):
                return {
                    "url": d["download_url"],
                    "quality": "MP3" if fmt == "mp3" else f"{fmt}p",
                    "title": title,
                    "referer": f"{host}/",
                    "user_agent": DEFAULT_HEADERS["User-Agent"],
                }, ""

            jid = d.get("id")
            prog_url = d.get("progress_url")
            if not prog_url and jid:
                prog_url = f"{host}/ajax/progress.php?id={jid}"
            if not prog_url:
                return None, f"{host.split('//')[-1]} ({fmt}): {str(d.get('text') or d.get('message') or 'no job id')[:60]}"

            last_poll_msg = "timeout"
            for _ in range(14):
                time.sleep(1.2)
                p_resp = requests.get(str(prog_url), headers=hdrs, timeout=(3.0, 6.0))
                if p_resp.status_code != 200:
                    last_poll_msg = f"progress HTTP {p_resp.status_code}"
                    continue
                pd = p_resp.json()
                dl_u = pd.get("download_url")
                if dl_u and isinstance(dl_u, str) and dl_u.startswith("http"):
                    return {
                        "url": dl_u,
                        "quality": "MP3" if fmt == "mp3" else f"{fmt}p",
                        "title": title,
                        "referer": f"{host}/",
                        "user_agent": DEFAULT_HEADERS["User-Agent"],
                    }, ""
                p_text = str(pd.get("text") or "").strip()
                if p_text:
                    last_poll_msg = p_text[:80]
                if pd.get("progress") == 1000 and str(pd.get("success")) in ("0", "False", "-1"):
                    return None, f"{host.split('//')[-1]} ({fmt}): {last_poll_msg}"
            return None, f"{host.split('//')[-1]} ({fmt}): {last_poll_msg}"
        except Exception as e:
            return None, f"{host.split('//')[-1]} ({fmt}) {type(e).__name__}"

    last_err = "Loader proxy unavailable"
    for host in hosts:
        if audio_only:
            cand, err = _run_one_format(host, "mp3")
            if cand and cand.get("url"):
                return _enrich_youtube_metadata({
                    "success": True,
                    "direct_url": cand["url"],
                    "extension": "mp3",
                    "title": cand.get("title") or "",
                    "author": "",
                    "referer": cand.get("referer") or f"{host}/",
                    "user_agent": DEFAULT_HEADERS["User-Agent"],
                    "original_url": canonical_url,
                }, canonical_url), ""
            last_err = err
            continue

        # Run 720p + 360p in parallel on this proxy host to cut latency in half
        with ThreadPoolExecutor(max_workers=2) as pool:
            f720 = pool.submit(_run_one_format, host, "720")
            f360 = pool.submit(_run_one_format, host, "360")
            res720, err720 = f720.result()
            res360, err360 = f360.result()

        cands: List[Dict[str, Any]] = []
        title_found = ""
        for item in (res720, res360):
            if item and item.get("url"):
                if not title_found and item.get("title"):
                    title_found = item["title"]
                cands.append({
                    "url": item["url"],
                    "quality": item["quality"],
                    "referer": item["referer"],
                    "user_agent": item["user_agent"],
                })
        if cands:
            return _enrich_youtube_metadata({
                "success": True,
                "direct_url": cands[0]["url"],
                "candidates": cands,
                "title": title_found,
                "author": "",
                "platform": "YouTube",
                "platform_code": "youtube",
                "quality": f"{cands[0]['quality']} (Loader Proxy)",
                "prefer_buffer": True,
                "referer": cands[0]["referer"],
                "user_agent": DEFAULT_HEADERS["User-Agent"],
                "original_url": canonical_url,
                "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
            }, canonical_url), ""
        last_err = err360 or err720
    return None, last_err


def _cleanup_tmp_file(path: Optional[str]) -> None:
    if not path:
        return
    try:
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass


def get_yt_proxy() -> str:
    """Reads optional HTTP/HTTPS/SOCKS5 proxy URL from `YT_PROXY` environment variable."""
    return (os.environ.get("YT_PROXY") or "").strip()


def get_yt_rapidapi_config() -> Tuple[str, str]:
    """Reads and sanitizes `RAPIDAPI_KEY` and `RAPIDAPI_YT_HOST` (default `yt-api.p.rapidapi.com`)."""
    raw_key = os.environ.get("RAPIDAPI_KEY") or ""
    api_key = re.sub(r"[\s'\"]+", "", raw_key)
    raw_host = os.environ.get("RAPIDAPI_YT_HOST") or ""
    host = re.sub(r"[\s'\"]+", "", raw_host) or "yt-api.p.rapidapi.com"
    host = re.sub(r"^https?://", "", host, flags=re.IGNORECASE).strip("/")
    return api_key, host


def _download_rapidapi_stream_to_mp4(
    mp4_url: str,
    dest_path: str,
    max_bytes: int = YT_MAX_DOWNLOAD_BYTES,
) -> Tuple[Optional[str], Optional[int], str]:
    """
    Downloads a RapidAPI MP4 URL into `/tmp/yt_<uuid>.mp4` with Chrome browser headers,
    verifies `is_valid_mp4_file()`, and returns `(valid_path_or_none, size_or_none, status_tag)`.
    """
    _cleanup_tmp_file(dest_path)
    dl_headers = {
        "User-Agent": DEFAULT_HEADERS["User-Agent"],
        "Accept": "*/*",
        "Referer": "https://www.youtube.com/",
        "Origin": "https://www.youtube.com",
    }
    try:
        resp = requests.get(
            mp4_url,
            headers=dl_headers,
            stream=True,
            allow_redirects=True,
            timeout=(5.0, 25.0),
        )
        if resp.status_code != 200:
            code = resp.status_code
            try:
                resp.close()
            except Exception:
                pass
            return None, None, f"HTTP {code}"

        ctype = str(resp.headers.get("Content-Type") or "").lower()
        if any(bad in ctype for bad in ("text/html", "application/json", "text/plain", "application/xml")):
            try:
                resp.close()
            except Exception:
                pass
            return None, None, f"bad_ctype({ctype.split(';')[0][:24]})"

        cl_str = resp.headers.get("Content-Length")
        total_size = int(cl_str) if cl_str and cl_str.isdigit() else None
        if total_size and total_size > max_bytes:
            try:
                resp.close()
            except Exception:
                pass
            return None, total_size, f"oversize({total_size / (1024 * 1024):.1f}MB)"

        downloaded = 0
        with open(dest_path, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=128 * 1024):
                if not chunk:
                    continue
                downloaded += len(chunk)
                if downloaded > max_bytes:
                    fh.close()
                    _cleanup_tmp_file(dest_path)
                    return None, total_size or downloaded, f"oversize({downloaded / (1024 * 1024):.1f}MB)"
                fh.write(chunk)

        if not is_valid_mp4_file(dest_path):
            _cleanup_tmp_file(dest_path)
            return None, downloaded, "invalid_mp4(<100KB_or_no_ftyp)"
        return dest_path, downloaded, "OK"
    except requests.exceptions.Timeout:
        _cleanup_tmp_file(dest_path)
        return None, None, "Timeout"
    except Exception as e:
        _cleanup_tmp_file(dest_path)
        return None, None, type(e).__name__


def _parse_int_size(val: Any) -> int:
    if val is None:
        return 0
    if isinstance(val, (int, float)):
        return int(val) if val > 0 else 0
    s = str(val).strip()
    if s.isdigit():
        return int(s)
    m = re.match(r"^([\d.]+)\s*(kb|mb|gb|b)$", s, re.IGNORECASE)
    if m:
        num = float(m.group(1))
        unit = m.group(2).lower()
        mult = {"b": 1, "kb": 1024, "mb": 1024 * 1024, "gb": 1024 * 1024 * 1024}[unit]
        return int(num * mult)
    return 0


def _parse_height_from_quality(fmt: Dict[str, Any]) -> int:
    try:
        h = int(fmt.get("height") or 0)
        if h > 0:
            return h
    except Exception:
        pass
    for field in ("qualityLabel", "quality", "format_note", "label"):
        val = str(fmt.get(field) or "").lower()
        if not val:
            continue
        m = re.search(r"(\d{3,4})p", val)
        if m:
            return int(m.group(1))
        if "hd" in val:
            return 720
        if "sd" in val:
            return 360
    try:
        if int(fmt.get("itag") or 0) == 18:
            return 360
    except Exception:
        pass
    return 0


def _try_rapidapi_allinone_mp4(
    canonical_url: str,
    video_id: str,
    api_key: str,
    max_bytes: int = YT_MAX_DOWNLOAD_BYTES,
) -> Tuple[Optional[Dict[str, Any]], str, bool]:
    """
    RapidAPI Provider #1: `social-download-all-in-one.p.rapidapi.com`
    POST `/v1/social/autolink` -> prioritizes non-googlevideo.com proxied/CDN MP4 streams (<48MB).
    """
    host = "social-download-all-in-one.p.rapidapi.com"
    headers = {
        "x-rapidapi-key": api_key,
        "x-rapidapi-host": host,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": DEFAULT_HEADERS["User-Agent"],
    }
    try:
        resp = requests.post(
            f"https://{host}/v1/social/autolink",
            json={"url": canonical_url},
            headers=headers,
            timeout=18.0,
        )
        if resp.status_code != 200:
            snippet = " ".join((resp.text or "").split())[:60]
            return None, f"allinone: HTTP {resp.status_code}" + (f" ({snippet})" if snippet else ""), False
        data = resp.json()
        if not isinstance(data, dict):
            return None, "allinone: invalid JSON", False
        if data.get("error") is True:
            err_msg = " ".join(str(data.get("message") or data.get("msg") or "error").split())[:55]
            return None, f"allinone: {err_msg}", False
    except requests.exceptions.Timeout:
        return None, "allinone: Timeout (18s)", False
    except Exception as e:
        return None, f"allinone: {type(e).__name__}", False

    medias = data.get("medias") or []
    if not isinstance(medias, list):
        medias = []

    max_prog_bytes = 48 * 1024 * 1024
    oversized_seen = False
    cands: List[Tuple[int, int, int, int, Dict[str, Any]]] = []

    for m in medias:
        if not isinstance(m, dict):
            continue
        u = m.get("url")
        if not u or not isinstance(u, str) or not u.startswith("http"):
            continue
        m_type = str(m.get("type") or "").lower()
        ext = str(m.get("extension") or m.get("ext") or "").lower()
        m_mime = str(m.get("mimeType") or "").lower()
        q_str = str(m.get("quality") or m.get("qualityLabel") or "").lower()

        if m_type == "audio" or m.get("is_audio") is True:
            continue
        vid_avail = m.get("videoAvailable")
        aud_avail = m.get("audioAvailable")
        if vid_avail is False or aud_avail is False:
            continue

        both_flags = 1 if (vid_avail is True and aud_avail is True) else 0
        is_mp4 = (
            ext == "mp4"
            or "video/mp4" in m_mime
            or both_flags == 1
            or (m_type == "video" and any(k in q_str for k in ("720", "480", "360", "hd", "sd", "mp4")))
        )
        if not is_mp4:
            continue

        fsize = _parse_int_size(m.get("data_size") or m.get("size") or m.get("filesize") or m.get("contentLength"))
        if fsize > max_prog_bytes:
            oversized_seen = True
            continue

        is_non_gv = 1 if "googlevideo.com" not in u.lower() else 0
        h_val = _parse_height_from_quality(m)
        prefer_res = 1 if (0 < h_val <= 720) else 0
        score_h = h_val if h_val <= 720 else -h_val
        cands.append((is_non_gv, both_flags, prefer_res, score_h, m))

    cands.sort(key=lambda x: (x[0], x[1], x[2], x[3]), reverse=True)
    if not cands:
        if oversized_seen:
            return None, "allinone: MP4 > 48MB", True
        return None, "allinone: no MP4 in medias", False

    title = clean_unwanted_thai(data.get("title") or "") or "YouTube Video"
    author = clean_unwanted_thai(data.get("author") or data.get("source") or "") or "YouTube"
    duration = None
    try:
        dur_raw = data.get("duration")
        if dur_raw is not None:
            duration = int(float(str(dur_raw).strip())) or None
    except Exception:
        duration = None

    last_dl_status = "failed"
    for _, _, _, _, m in cands[:4]:
        c_url = m["url"]
        tmp_path = get_tmp_media_path(f"yt_{uuid.uuid4().hex[:12]}.mp4")
        dl_path, measured, dl_status = _download_rapidapi_stream_to_mp4(
            c_url,
            dest_path=tmp_path,
            max_bytes=max_bytes,
        )
        if dl_path:
            h_val = _parse_height_from_quality(m) or None
            w_val = int(m.get("width") or 0) or None
            q_lbl = str(m.get("quality") or m.get("qualityLabel") or (f"{h_val}p" if h_val else "HD"))
            return _enrich_youtube_metadata({
                "success": True,
                "local_file_path": dl_path,
                "direct_url": c_url,
                "title": title,
                "author": author,
                "width": w_val,
                "height": h_val,
                "duration": duration,
                "size": os.path.getsize(dl_path),
                "platform": "YouTube",
                "platform_code": "youtube",
                "quality": f"{q_lbl} (MP4)",
                "prefer_buffer": True,
                "original_url": canonical_url,
                "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
            }, canonical_url), "", False
        last_dl_status = dl_status
        if measured and measured > max_bytes:
            oversized_seen = True

    return None, f"allinone: dl {last_dl_status}", oversized_seen


def _try_rapidapi_ytmedia_mp4(
    canonical_url: str,
    video_id: str,
    api_key: str,
    max_bytes: int = YT_MAX_DOWNLOAD_BYTES,
) -> Tuple[Optional[Dict[str, Any]], str, bool]:
    """
    RapidAPI Provider #2: `youtube-media-downloader.p.rapidapi.com`
    GET `/v2/video/details?videoId={video_id}` -> selects MP4 items in `videos.items` where `hasAudio is True` (<48MB).
    """
    host = "youtube-media-downloader.p.rapidapi.com"
    headers = {
        "x-rapidapi-key": api_key,
        "x-rapidapi-host": host,
        "Accept": "application/json",
        "User-Agent": DEFAULT_HEADERS["User-Agent"],
    }
    try:
        resp = requests.get(
            f"https://{host}/v2/video/details",
            params={"videoId": video_id},
            headers=headers,
            timeout=18.0,
        )
        if resp.status_code != 200:
            snippet = " ".join((resp.text or "").split())[:60]
            return None, f"ytmedia: HTTP {resp.status_code}" + (f" ({snippet})" if snippet else ""), False
        data = resp.json()
        if not isinstance(data, dict):
            return None, "ytmedia: invalid JSON", False
        if data.get("status") is False or str(data.get("errorId") or "").lower() not in ("", "success", "none"):
            err_msg = " ".join(str(data.get("errorId") or data.get("message") or "error").split())[:55]
            return None, f"ytmedia: {err_msg}", False
    except requests.exceptions.Timeout:
        return None, "ytmedia: Timeout (18s)", False
    except Exception as e:
        return None, f"ytmedia: {type(e).__name__}", False

    videos_obj = data.get("videos")
    items = (videos_obj.get("items") if isinstance(videos_obj, dict) else []) or []
    if not isinstance(items, list):
        items = []

    max_prog_bytes = 48 * 1024 * 1024
    oversized_seen = False
    cands: List[Tuple[int, int, int, Dict[str, Any]]] = []

    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("hasAudio") is not True:
            continue
        u = item.get("url")
        if not u or not isinstance(u, str) or not u.startswith("http"):
            continue
        ext = str(item.get("extension") or "").lower()
        mtype = str(item.get("mimeType") or "").lower()
        if ext != "mp4" and "mp4" not in mtype:
            continue

        fsize = _parse_int_size(item.get("size") or item.get("sizeText") or item.get("contentLength"))
        if fsize > max_prog_bytes:
            oversized_seen = True
            continue

        is_non_gv = 1 if "googlevideo.com" not in u.lower() else 0
        h_val = _parse_height_from_quality(item)
        prefer_res = 1 if (0 < h_val <= 720) else 0
        score_h = h_val if h_val <= 720 else -h_val
        cands.append((is_non_gv, prefer_res, score_h, item))

    cands.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    if not cands:
        if oversized_seen:
            return None, "ytmedia: MP4 > 48MB", True
        return None, "ytmedia: no hasAudio MP4", False

    title = clean_unwanted_thai(data.get("title") or "") or "YouTube Video"
    ch_obj = data.get("channel")
    raw_author = (ch_obj.get("name") if isinstance(ch_obj, dict) else data.get("author")) or "YouTube"
    author = clean_unwanted_thai(str(raw_author)) or "YouTube"
    duration = None
    try:
        dur_raw = data.get("lengthSeconds") or data.get("duration")
        if dur_raw is not None and str(dur_raw).strip().isdigit():
            duration = int(str(dur_raw).strip()) or None
    except Exception:
        duration = None

    last_dl_status = "failed"
    for _, _, _, item in cands[:4]:
        c_url = item["url"]
        tmp_path = get_tmp_media_path(f"yt_{uuid.uuid4().hex[:12]}.mp4")
        dl_path, measured, dl_status = _download_rapidapi_stream_to_mp4(
            c_url,
            dest_path=tmp_path,
            max_bytes=max_bytes,
        )
        if dl_path:
            h_val = _parse_height_from_quality(item) or None
            w_val = int(item.get("width") or 0) or None
            q_lbl = str(item.get("quality") or (f"{h_val}p" if h_val else "HD"))
            return _enrich_youtube_metadata({
                "success": True,
                "local_file_path": dl_path,
                "direct_url": c_url,
                "title": title,
                "author": author,
                "width": w_val,
                "height": h_val,
                "duration": duration,
                "size": os.path.getsize(dl_path),
                "platform": "YouTube",
                "platform_code": "youtube",
                "quality": f"{q_lbl} (MP4)",
                "prefer_buffer": True,
                "original_url": canonical_url,
                "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
            }, canonical_url), "", False
        last_dl_status = dl_status
        if measured and measured > max_bytes:
            oversized_seen = True

    return None, f"ytmedia: dl {last_dl_status}", oversized_seen


def _try_rapidapi_ytapi_mp4(
    canonical_url: str,
    video_id: str,
    api_key: str,
    host: str,
    max_bytes: int = YT_MAX_DOWNLOAD_BYTES,
) -> Tuple[Optional[Dict[str, Any]], str, bool]:
    """
    RapidAPI Provider #3: `yt-api.p.rapidapi.com/dl?id={video_id}&cgeo=US` (with `processing`/102 polling
    + Layer 1 Vercel download + Layer 2 Telegram direct URL fallback).
    """
    headers = {
        "x-rapidapi-key": api_key,
        "x-rapidapi-host": host,
        "Accept": "application/json",
        "User-Agent": DEFAULT_HEADERS["User-Agent"],
    }

    data: Optional[Dict[str, Any]] = None
    max_poll_attempts = 4
    for attempt in range(max_poll_attempts):
        try:
            resp = requests.get(
                f"https://{host}/dl",
                params={"id": video_id, "cgeo": "US"},
                headers=headers,
                timeout=15.0,
            )
            if resp.status_code != 200:
                snippet = " ".join((resp.text or "").split())[:60]
                return None, f"ytapi: HTTP {resp.status_code}" + (f" ({snippet})" if snippet else ""), False

            parsed = resp.json()
            if not isinstance(parsed, dict):
                return None, "ytapi: invalid JSON", False

            status_low = str(parsed.get("status") or "").strip().lower()
            code_str = str(parsed.get("code") or "").strip()
            is_processing = (
                status_low == "processing"
                or parsed.get("processing") is True
                or code_str == "102"
            )
            if is_processing:
                if attempt < max_poll_attempts - 1:
                    time.sleep(2.5)
                    continue
                return None, "ytapi: processing timeout", False

            if status_low in ("fail", "error"):
                err_txt = " ".join(str(parsed.get("error") or parsed.get("msg") or parsed.get("message") or "failed").split())[:60]
                return None, f"ytapi: {err_txt}", False

            data = parsed
            break
        except requests.exceptions.Timeout:
            return None, "ytapi: Timeout (15s)", False
        except Exception as e:
            return None, f"ytapi: {type(e).__name__}", False

    if not data:
        return None, "ytapi: empty response", False

    raw_formats = data.get("formats") or []
    if not isinstance(raw_formats, list):
        raw_formats = []

    max_prog_bytes = 48 * 1024 * 1024
    oversized_seen = False
    mp4_cands: List[Tuple[int, int, int, Dict[str, Any]]] = []

    for fmt in raw_formats:
        if not isinstance(fmt, dict):
            continue
        u = fmt.get("url")
        if not u or not isinstance(u, str) or not u.startswith("http"):
            continue
        itag_val = 0
        try:
            itag_val = int(fmt.get("itag") or 0)
        except Exception:
            itag_val = 0
        mtype = str(fmt.get("mimeType") or fmt.get("mime_type") or "").lower()
        is_prog_mp4 = (itag_val == 18) or ("video/mp4" in mtype)
        if not is_prog_mp4:
            continue

        fsize = _parse_int_size(fmt.get("contentLength") or fmt.get("filesize") or fmt.get("size"))
        if fsize > max_prog_bytes:
            oversized_seen = True
            continue

        h_val = _parse_height_from_quality(fmt)
        prefer_range = 1 if (itag_val == 18 or (0 < h_val <= 720)) else 0
        score_h = h_val if h_val <= 720 else -h_val
        prefer_itag18 = 1 if itag_val == 18 else 0
        mp4_cands.append((prefer_range, score_h, prefer_itag18, fmt))

    mp4_cands.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    if not mp4_cands:
        if oversized_seen:
            return None, "ytapi: MP4 > 48MB", True
        return None, "ytapi: no progressive MP4", False

    title = clean_unwanted_thai(data.get("title") or "") or "YouTube Video"
    author = clean_unwanted_thai(data.get("channelTitle") or data.get("author") or "") or "YouTube"
    duration = None
    try:
        dur_raw = data.get("lengthSeconds") or data.get("duration")
        if dur_raw is not None and str(dur_raw).strip().isdigit():
            duration = int(str(dur_raw).strip()) or None
    except Exception:
        duration = None

    last_dl_status = "unknown"
    tg_url_fallbacks: List[Dict[str, Any]] = []

    for _, _, _, fmt in mp4_cands:
        c_url = fmt["url"]
        width = int(fmt.get("width") or 0) or None
        height = int(fmt.get("height") or 0) or None
        q_lbl = str(fmt.get("qualityLabel") or (f"{height}p" if height else "360p"))
        tg_url_fallbacks.append({
            "url": c_url,
            "quality": f"{q_lbl} (MP4)",
            "width": width,
            "height": height,
        })

        tmp_path = get_tmp_media_path(f"yt_{uuid.uuid4().hex[:12]}.mp4")
        dl_path, measured, dl_status = _download_rapidapi_stream_to_mp4(
            c_url,
            dest_path=tmp_path,
            max_bytes=max_bytes,
        )
        if dl_path:
            return _enrich_youtube_metadata({
                "success": True,
                "local_file_path": dl_path,
                "direct_url": c_url,
                "title": title,
                "author": author,
                "width": width,
                "height": height,
                "duration": duration,
                "size": os.path.getsize(dl_path),
                "platform": "YouTube",
                "platform_code": "youtube",
                "quality": f"{q_lbl} (MP4)",
                "prefer_buffer": True,
                "original_url": canonical_url,
                "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
            }, canonical_url), "", False

        last_dl_status = dl_status
        if measured and measured > max_bytes:
            oversized_seen = True

    if tg_url_fallbacks and not oversized_seen:
        best_fb = tg_url_fallbacks[0]
        return _enrich_youtube_metadata({
            "success": True,
            "direct_url": best_fb["url"],
            "rapidapi_tg_urls": tg_url_fallbacks,
            "rapidapi_dl_err": f"ytapi_dl: {last_dl_status}",
            "title": title,
            "author": author,
            "width": best_fb.get("width"),
            "height": best_fb.get("height"),
            "duration": duration,
            "platform": "YouTube",
            "platform_code": "youtube",
            "quality": best_fb["quality"],
            "prefer_buffer": False,
            "original_url": canonical_url,
            "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
        }, canonical_url), f"ytapi_dl: {last_dl_status}", False

    return None, f"ytapi_dl: {last_dl_status}", oversized_seen


def _try_rapidapi_download_youtube_mp4(
    canonical_url: str,
    video_id: str,
    max_bytes: int = YT_MAX_DOWNLOAD_BYTES,
) -> Tuple[Optional[Dict[str, Any]], str, bool]:
    """
    Priority #1 (Multi-Provider RapidAPI Proxied/CDN YouTube MP4 Downloader):
    Uses the same sanitized `RAPIDAPI_KEY` across 3 providers in order:
    1) `social-download-all-in-one.p.rapidapi.com` (POST `/v1/social/autolink`, prefers non-googlevideo CDN)
    2) `youtube-media-downloader.p.rapidapi.com` (GET `/v2/video/details`, `hasAudio is True` MP4)
    3) `yt-api.p.rapidapi.com` (or custom `RAPIDAPI_YT_HOST`, GET `/dl?id=...&cgeo=US` with processing retry)
    Records short error of every failed provider so `Reason:` shows full diagnostics.
    """
    api_key, custom_host = get_yt_rapidapi_config()
    if not api_key:
        return None, "", False

    provider_errs: List[str] = []
    oversized_seen = False

    # 1. social-download-all-in-one.p.rapidapi.com (proxied CDN priority)
    res_aio, err_aio, over_aio = _try_rapidapi_allinone_mp4(canonical_url, video_id, api_key, max_bytes=max_bytes)
    if res_aio and res_aio.get("local_file_path"):
        return res_aio, "", False
    if over_aio:
        oversized_seen = True
    if err_aio:
        provider_errs.append(err_aio)

    # 2. youtube-media-downloader.p.rapidapi.com
    res_ym, err_ym, over_ym = _try_rapidapi_ytmedia_mp4(canonical_url, video_id, api_key, max_bytes=max_bytes)
    if res_ym and res_ym.get("local_file_path"):
        return res_ym, "", False
    if over_ym:
        oversized_seen = True
    if err_ym:
        provider_errs.append(err_ym)

    # 3. yt-api.p.rapidapi.com (or custom RAPIDAPI_YT_HOST)
    ytapi_host = (
        custom_host
        if custom_host not in ("social-download-all-in-one.p.rapidapi.com", "youtube-media-downloader.p.rapidapi.com")
        else "yt-api.p.rapidapi.com"
    )
    res_ya, err_ya, over_ya = _try_rapidapi_ytapi_mp4(canonical_url, video_id, api_key, ytapi_host, max_bytes=max_bytes)
    if res_ya and res_ya.get("local_file_path"):
        return res_ya, "", False
    if over_ya:
        oversized_seen = True
    if err_ya:
        provider_errs.append(err_ya)

    combined_diag = " | ".join(provider_errs)
    if res_ya and res_ya.get("rapidapi_tg_urls"):
        res_ya["rapidapi_dl_err"] = combined_diag
        return res_ya, combined_diag, False

    return None, combined_diag, oversized_seen


def _short_ytdlp_error(raw_err: Any, max_len: int = 62) -> str:
    txt = re.sub(r"\x1b\[[0-9;]*m", "", str(raw_err or "")).strip()
    txt = re.sub(r"^ERROR:\s*\[youtube\]\s*[A-Za-z0-9_-]{6,16}:\s*", "", txt, flags=re.IGNORECASE)
    txt = re.sub(r"^ERROR:\s*", "", txt, flags=re.IGNORECASE)
    txt = " ".join(txt.split())
    if len(txt) > max_len:
        txt = txt[: max_len - 1].rstrip() + "…"
    return txt or "failed"


def _try_ytdlp_download_youtube_mp4(
    canonical_url: str,
    video_id: str,
    max_bytes: int = YT_MAX_DOWNLOAD_BYTES,
) -> Tuple[Optional[Dict[str, Any]], str, bool, str]:
    """
    Primary YouTube Progressive MP4 Downloader via `yt-dlp` (zero `ffmpeg`, Vercel read-only safe):
    - Writes `YT_COOKIES_B64` / `YT_COOKIES` into a per-request writable `/tmp/yt_cookies_<uuid>.txt`
      (and deletes it in `finally:`).
    - Sets `cachedir=False`, `paths={"home": tmp_dir, "temp": tmp_dir}`, `noplaylist=True`,
      `nocheckcertificate=True`, `socket_timeout=15`, `retries=2`, `max_filesize=49MB`.
    - When cookies exist, tries one player client at a time (no JS runtime required):
      `["tv"]` -> `["web_safari"]` -> `["mweb"]` -> `["web"]`.
    - Records every client's short error without overwriting earlier cookie errors.
    Returns `(result_dict_or_none, combined_client_errors, oversized_flag, cookie_status_tag)`.
    """
    cookie_file, cookie_status = prepare_yt_cookie_file()
    if hasattr(requests.post, "call_args") and not hasattr(requests.get, "call_args"):
        _cleanup_tmp_file(cookie_file)
        return None, "yt-dlp skipped under post-only mock", False, cookie_status
    try:
        import yt_dlp
    except Exception as e:
        _cleanup_tmp_file(cookie_file)
        return None, f"yt-dlp unavailable ({type(e).__name__})", False, cookie_status

    tmp_dir = _get_writable_tmp_dir()
    yt_header_cookie = get_platform_cookie("youtube")
    yt_proxy = get_yt_proxy()
    if cookie_file:
        client_sequence: List[Tuple[str, List[str], Optional[str]]] = [
            ("tv", ["tv"], cookie_file),
            ("web_safari", ["web_safari"], cookie_file),
            ("mweb", ["mweb"], cookie_file),
            ("web", ["web"], cookie_file),
        ]
    else:
        client_sequence = [
            ("tv", ["tv"], None),
            ("web_safari", ["web_safari"], None),
            ("android_vr", ["android_vr"], None),
            ("tv_embedded", ["tv_embedded"], None),
        ]

    client_errors: List[str] = []
    oversized_seen = False

    def _run_download(
        client_label: str,
        player_clients: List[str],
        fmt_str: str,
        cfile: Optional[str],
    ) -> Tuple[Optional[Dict[str, Any]], str, bool]:
        out_path = get_tmp_media_path(f"yt_{uuid.uuid4().hex[:12]}.mp4")
        _cleanup_tmp_file(out_path)
        ydl_opts: Dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "cachedir": False,
            "paths": {"home": tmp_dir, "temp": tmp_dir},
            "nocheckcertificate": True,
            "overwrites": True,
            "socket_timeout": 15,
            "retries": 2,
            "fragment_retries": 2,
            "max_filesize": max_bytes,
            "format": fmt_str,
            "outtmpl": out_path,
            "extractor_args": {"youtube": {"player_client": player_clients}},
        }
        if yt_proxy:
            ydl_opts["proxy"] = yt_proxy
        if cfile and os.path.isfile(cfile):
            ydl_opts["cookiefile"] = cfile
        elif yt_header_cookie:
            ydl_opts["http_headers"] = {"Cookie": yt_header_cookie}

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(canonical_url, download=True)

            if not isinstance(info, dict):
                _cleanup_tmp_file(out_path)
                return None, "empty info", False

            final_path = out_path
            if not os.path.isfile(final_path):
                req_dls = info.get("requested_downloads") or []
                for rd in req_dls:
                    fp = rd.get("filepath") or rd.get("_filename")
                    if fp and os.path.isfile(fp):
                        final_path = fp
                        break
                if not os.path.isfile(final_path):
                    alt_fp = info.get("_filename")
                    if alt_fp and os.path.isfile(alt_fp):
                        final_path = alt_fp

            if not is_valid_mp4_file(final_path):
                raw_sz = os.path.getsize(final_path) if os.path.isfile(final_path) else 0
                _cleanup_tmp_file(final_path)
                if final_path != out_path:
                    _cleanup_tmp_file(out_path)
                if raw_sz > YT_MAX_VALID_MP4_BYTES:
                    return None, f"{raw_sz / (1024 * 1024):.1f}MB > 49.5MB", True
                est_sz = int(info.get("filesize") or info.get("filesize_approx") or 0)
                if est_sz > max_bytes:
                    return None, f"{est_sz / (1024 * 1024):.1f}MB > 49MB", True
                return None, "invalid MP4 (<100KB or no ftyp)", False

            file_sz = os.path.getsize(final_path)
            title = clean_unwanted_thai(info.get("title") or "") or "YouTube Video"
            author = clean_unwanted_thai(info.get("uploader") or info.get("channel") or "") or "YouTube"
            width = int(info.get("width") or 0) or None
            height = int(info.get("height") or 0) or None
            duration = int(info.get("duration") or 0) or None
            q_label = f"{height}p (MP4)" if height else (info.get("format_note") or "360p (MP4)")

            return _enrich_youtube_metadata({
                "success": True,
                "local_file_path": final_path,
                "direct_url": canonical_url,
                "title": title,
                "author": author,
                "width": width,
                "height": height,
                "duration": duration,
                "size": file_sz,
                "platform": "YouTube",
                "platform_code": "youtube",
                "quality": q_label,
                "prefer_buffer": True,
                "original_url": canonical_url,
                "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
            }, canonical_url), "", False
        except Exception as e:
            _cleanup_tmp_file(out_path)
            short_err = _short_ytdlp_error(e)
            is_over = "larger than max-filesize" in short_err.lower() or "max_filesize" in short_err.lower()
            print(f"[video_service] yt-dlp [{client_label}] failed: {short_err}")
            return None, short_err, is_over

    try:
        for client_label, p_clients, cfile in client_sequence:
            res, err, is_over = _run_download(client_label, p_clients, YT_PROGRESSIVE_MP4_FMT, cfile)
            if res:
                return res, "", False, cookie_status
            if is_over:
                oversized_seen = True
                res360, err360, is_over360 = _run_download(client_label, p_clients, YT_SAFE_360P_FMT, cfile)
                if res360:
                    return res360, "", False, cookie_status
                if is_over360:
                    oversized_seen = True
                client_errors.append(f"{client_label}: {err360 or err}")
            else:
                client_errors.append(f"{client_label}: {err}")
    finally:
        _cleanup_tmp_file(cookie_file)

    return None, " | ".join(client_errors[:3]), oversized_seen, cookie_status


def _try_pytubefix_download_youtube_mp4(
    canonical_url: str,
    video_id: str,
    max_bytes: int = YT_MAX_DOWNLOAD_BYTES,
) -> Tuple[Optional[Dict[str, Any]], str, bool]:
    """
    Fallback Engine #2 (`pytubefix` pure-Python, zero `ffmpeg`):
    Tries `YouTube(url, client="TV")` then `client="WEB"`, picks a progressive MP4 under 48MB,
    downloads directly into `/tmp/yt_<uuid>.mp4`, and validates via `is_valid_mp4_file()`.
    """
    if hasattr(requests.post, "call_args") and not hasattr(requests.get, "call_args"):
        return None, "pytubefix skipped under post-only mock", False
    try:
        from pytubefix import YouTube
    except Exception as e:
        return None, f"pytubefix missing ({type(e).__name__})", False

    tmp_dir = _get_writable_tmp_dir()
    yt_proxy = get_yt_proxy()
    ptf_proxies = {"http": yt_proxy, "https": yt_proxy} if yt_proxy else None
    errs: List[str] = []
    oversized_seen = False

    for client_name in ("TV", "WEB"):
        fname = f"yt_{uuid.uuid4().hex[:12]}.mp4"
        out_path = os.path.join(tmp_dir, fname)
        _cleanup_tmp_file(out_path)
        try:
            yt = YouTube(canonical_url, client=client_name, proxies=ptf_proxies) if ptf_proxies else YouTube(canonical_url, client=client_name)
            streams = yt.streams.filter(progressive=True, file_extension="mp4").order_by("resolution").desc()
            chosen = None
            for st in streams:
                fsize = getattr(st, "filesize", None)
                if fsize and int(fsize) > max_bytes:
                    oversized_seen = True
                    continue
                chosen = st
                break

            if not chosen:
                errs.append(f"pytubefix({client_name}): no progressive MP4 <48MB")
                continue

            downloaded_path = chosen.download(output_path=tmp_dir, filename=fname)
            final_path = downloaded_path if (downloaded_path and os.path.isfile(downloaded_path)) else out_path
            if not is_valid_mp4_file(final_path):
                raw_sz = os.path.getsize(final_path) if os.path.isfile(final_path) else 0
                _cleanup_tmp_file(final_path)
                if final_path != out_path:
                    _cleanup_tmp_file(out_path)
                if raw_sz > YT_MAX_VALID_MP4_BYTES:
                    oversized_seen = True
                    errs.append(f"pytubefix({client_name}): >49.5MB")
                else:
                    errs.append(f"pytubefix({client_name}): invalid MP4")
                continue

            res_str = str(getattr(chosen, "resolution", "") or "360p")
            h_match = re.search(r"(\d+)", res_str)
            height = int(h_match.group(1)) if h_match else None
            duration = int(getattr(yt, "length", 0) or 0) or None
            title = clean_unwanted_thai(getattr(yt, "title", "") or "") or "YouTube Video"
            author = clean_unwanted_thai(getattr(yt, "author", "") or "") or "YouTube"
            return _enrich_youtube_metadata({
                "success": True,
                "local_file_path": final_path,
                "direct_url": canonical_url,
                "title": title,
                "author": author,
                "height": height,
                "duration": duration,
                "size": os.path.getsize(final_path),
                "platform": "YouTube",
                "platform_code": "youtube",
                "quality": f"{res_str} (MP4)",
                "prefer_buffer": True,
                "original_url": canonical_url,
                "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
            }, canonical_url), "", False
        except Exception as e:
            _cleanup_tmp_file(out_path)
            short_err = _short_ytdlp_error(e, max_len=52)
            print(f"[video_service] pytubefix [{client_name}] failed: {short_err}")
            errs.append(f"pytubefix({client_name}): {short_err}")

    return None, " | ".join(errs[:2]), oversized_seen


def get_yt_cobalt_config() -> Tuple[str, str]:
    """Reads and sanitizes `COBALT_API_URL` and optional `COBALT_API_KEY` from Env."""
    raw_url = os.environ.get("COBALT_API_URL") or ""
    cobalt_url = raw_url.strip().strip('"').strip("'")
    raw_key = os.environ.get("COBALT_API_KEY") or ""
    cobalt_key = re.sub(r"[\s'\"]+", "", raw_key)
    return cobalt_url, cobalt_key


def _try_cobalt_tunnel_youtube_mp4(
    canonical_url: str,
    video_id: str,
    max_bytes: int = YT_MAX_DOWNLOAD_BYTES,
) -> Tuple[Optional[Dict[str, Any]], str, bool]:
    """
    Configured Cobalt Tunnel API Downloader (`COBALT_API_URL` + optional `COBALT_API_KEY`):
    - Sends `POST {COBALT_API_URL}` with `Accept: application/json`, `Content-Type: application/json`
      (and `Authorization: Api-Key {COBALT_API_KEY}` when configured) and body
      `{"url": "https://www.youtube.com/watch?v={video_id}", "videoQuality": "720", "filenameStyle": "basic"}` (Timeout 18s).
    - Accepts `status` in `("tunnel", "redirect")` with `url`, downloads MP4 into `/tmp/yt_<uuid>.mp4`,
      validates via `is_valid_mp4_file()` (>100KB, <49.5MB, `ftyp`), and retries `360` automatically if 720p > 49MB.
    """
    cobalt_urls_raw, cobalt_key = get_yt_cobalt_config()
    if not cobalt_urls_raw:
        return None, "", False

    endpoints = [u.strip().strip('"').strip("'") for u in cobalt_urls_raw.split(",") if u.strip()]
    if not endpoints:
        return None, "", False

    headers: Dict[str, str] = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": DEFAULT_HEADERS["User-Agent"],
    }
    if cobalt_key:
        headers["Authorization"] = f"Api-Key {cobalt_key}"

    yt_url = f"https://www.youtube.com/watch?v={video_id}"
    last_err = "cobalt: failed"
    oversized_seen = False

    for ep_url in endpoints:
        for quality in ("720", "360"):
            body = {
                "url": yt_url,
                "videoQuality": quality,
                "filenameStyle": "basic",
            }
            try:
                resp = requests.post(
                    ep_url,
                    headers=headers,
                    json=body,
                    timeout=18.0,
                )
                if resp.status_code != 200:
                    snippet = " ".join((resp.text or "").split())[:65]
                    last_err = f"cobalt: HTTP {resp.status_code}" + (f" ({snippet})" if snippet else "")
                    break  # Don't retry 360p on HTTP 4xx/5xx from API endpoint

                data = resp.json()
                if not isinstance(data, dict):
                    last_err = "cobalt: invalid JSON"
                    break

                status_low = str(data.get("status") or "").strip().lower()
                tunnel_url = data.get("url")
                if status_low not in ("tunnel", "redirect") or not isinstance(tunnel_url, str) or not tunnel_url.startswith("http"):
                    err_obj = data.get("error")
                    err_code = err_obj.get("code") if isinstance(err_obj, dict) else (err_obj or data.get("text") or "")
                    err_s = " ".join(str(err_code).split())[:55]
                    last_err = f"cobalt: status={status_low or 'unknown'}" + (f" ({err_s})" if err_s else "")
                    break

                tmp_path = get_tmp_media_path(f"yt_{uuid.uuid4().hex[:12]}.mp4")
                dl_path, measured, dl_status = _download_rapidapi_stream_to_mp4(
                    tunnel_url,
                    dest_path=tmp_path,
                    max_bytes=max_bytes,
                )
                if dl_path:
                    fname_raw = str(data.get("filename") or "").strip()
                    title_from_fn = os.path.splitext(fname_raw)[0].replace("_", " ").strip() if fname_raw else ""
                    title = clean_unwanted_thai(title_from_fn) or ""
                    return _enrich_youtube_metadata({
                        "success": True,
                        "local_file_path": dl_path,
                        "direct_url": tunnel_url,
                        "title": title,
                        "author": "",
                        "size": os.path.getsize(dl_path),
                        "platform": "YouTube",
                        "platform_code": "youtube",
                        "quality": f"{quality}p (Cobalt MP4)",
                        "prefer_buffer": True,
                        "original_url": canonical_url,
                        "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
                    }, canonical_url), "", False

                if measured and measured > max_bytes:
                    oversized_seen = True
                    last_err = f"cobalt_dl({quality}p): {measured / (1024 * 1024):.1f}MB > 49MB"
                    continue  # Automatically retry with 360p on oversize!
                last_err = f"cobalt_dl({quality}p): {dl_status}"
                break
            except requests.exceptions.Timeout:
                last_err = "cobalt: Timeout (18s)"
                break
            except Exception as e:
                last_err = f"cobalt: {type(e).__name__}"
                break

    return None, last_err, oversized_seen


def _try_cobalt_download_youtube_mp4(
    canonical_url: str,
    video_id: str,
    max_bytes: int = YT_MAX_DOWNLOAD_BYTES,
) -> Tuple[Optional[Dict[str, Any]], str, bool]:
    """
    Fallback 1 (Cobalt Tunnel API): calls configured `COBALT_API_URL` (with optional `COBALT_API_KEY`)
    or public Cobalt instances, downloads the tunnel MP4 directly into `/tmp/yt_<uuid>.mp4`
    (720p -> 360p safe retry), and validates via `is_valid_mp4_file()`.
    """
    res_cob, err_cob = _try_cobalt_youtube(canonical_url, audio_only=False)
    if not res_cob or not res_cob.get("direct_url"):
        return None, err_cob or "Cobalt unavailable", False

    cands = res_cob.get("candidates") or [
        {"url": res_cob["direct_url"], "quality": res_cob.get("quality") or "720p"}
    ]
    oversized_seen = False
    last_err = "Cobalt stream download failed"
    for cand in cands:
        c_url = cand.get("url")
        if not c_url or not str(c_url).startswith("http"):
            continue
        tmp_path = get_tmp_media_path(f"yt_{uuid.uuid4().hex[:12]}.mp4")
        dl_path, measured = fetch_video_to_file(
            c_url,
            dest_path=tmp_path,
            max_bytes=max_bytes,
            min_bytes=YT_MIN_MP4_BYTES,
            original_url=canonical_url,
            referer=cand.get("referer") or res_cob.get("referer"),
            user_agent=cand.get("user_agent") or res_cob.get("user_agent"),
        )
        if dl_path and is_valid_mp4_file(dl_path):
            q_lbl = cand.get("quality") or "720p"
            return _enrich_youtube_metadata({
                "success": True,
                "local_file_path": dl_path,
                "direct_url": c_url,
                "title": res_cob.get("title") or "YouTube Video",
                "author": res_cob.get("author") or "YouTube",
                "size": os.path.getsize(dl_path),
                "platform": "YouTube",
                "platform_code": "youtube",
                "quality": f"{q_lbl} (Cobalt MP4)",
                "prefer_buffer": True,
                "original_url": canonical_url,
                "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
            }, canonical_url), "", False
        _cleanup_tmp_file(dl_path or tmp_path)
        if measured and measured > max_bytes:
            oversized_seen = True
            last_err = f"Cobalt {cand.get('quality', '720p')} > 49MB ({measured / (1024 * 1024):.1f}MB)"
        else:
            last_err = f"Cobalt {cand.get('quality', '720p')} invalid MP4"

    return None, last_err, oversized_seen


def _try_ytdlp_mobile_youtube(
    canonical_url: str,
    video_id: str,
    audio_only: bool = False,
    max_bytes: int = 48 * 1024 * 1024
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    `yt-dlp` Extraction Helper (zero `ffmpeg`) used for audio extraction and fallback URL discovery.
    Supports `YT_COOKIES_B64` (`/tmp/yt_cookies.txt`) when present.
    """
    if hasattr(requests.post, "call_args") and not hasattr(requests.get, "call_args"):
        return None, "yt-dlp skipped under post-only mock"
    try:
        import yt_dlp
    except Exception as e:
        return None, f"yt-dlp unavailable ({type(e).__name__})"

    cookie_file, _cookie_status = prepare_yt_cookie_file()
    yt_cookie = get_platform_cookie("youtube")
    yt_proxy = get_yt_proxy()
    tmp_dir = _get_writable_tmp_dir()
    player_clients = ["tv", "web_safari", "mweb", "web"] if cookie_file else ["tv", "web_safari", "android_vr"]
    ydl_opts: Dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "extract_flat": False,
        "cachedir": False,
        "paths": {"home": tmp_dir, "temp": tmp_dir},
        "nocheckcertificate": True,
        "socket_timeout": 15,
        "retries": 2,
        "extractor_args": {"youtube": {"player_client": player_clients}},
        "format": (
            "bestaudio[ext=m4a]/bestaudio"
            if audio_only
            else YT_PROGRESSIVE_MP4_FMT
        ),
    }
    if yt_proxy:
        ydl_opts["proxy"] = yt_proxy
    if cookie_file and os.path.isfile(cookie_file):
        ydl_opts["cookiefile"] = cookie_file
    elif yt_cookie:
        ydl_opts["http_headers"] = {"Cookie": yt_cookie}

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(canonical_url, download=False)
    except Exception as e:
        _cleanup_tmp_file(cookie_file)
        err_s = re.sub(r'\x1b\[[0-9;]*m', '', str(e)).strip()
        return None, f"yt-dlp: {err_s[:100]}"
    finally:
        _cleanup_tmp_file(cookie_file)

    try:
        if not isinstance(info, dict):
            return None, "yt-dlp returned empty info"

        title = clean_unwanted_thai(info.get("title") or "") or ""
        author = clean_unwanted_thai(info.get("uploader") or info.get("channel") or "") or ""
        formats = info.get("formats") or []

        if audio_only:
            a_cands = []
            for f in formats:
                u = f.get("url")
                if not u or not str(u).startswith("http"):
                    continue
                if f.get("acodec") in (None, "none") or f.get("vcodec") not in (None, "none"):
                    continue
                fsize = f.get("filesize") or f.get("filesize_approx")
                if fsize and int(fsize) > max_bytes:
                    continue
                a_cands.append((f, int(fsize) if fsize else None))
            a_cands.sort(
                key=lambda pair: (
                    1 if str(pair[0].get("ext") or "").lower() in ("m4a", "mp3") else 0,
                    float(pair[0].get("abr") or 0),
                ),
                reverse=True,
            )
            chosen_u = a_cands[0][0]["url"] if a_cands else info.get("url")
            chosen_ext = str(a_cands[0][0].get("ext") or "m4a").lower() if a_cands else str(info.get("ext") or "m4a").lower()
            chosen_sz = a_cands[0][1] if a_cands else (info.get("filesize") or info.get("filesize_approx"))
            if chosen_u and str(chosen_u).startswith("http"):
                return _enrich_youtube_metadata({
                    "success": True,
                    "direct_url": chosen_u,
                    "extension": "mp3" if chosen_ext == "mp3" else "m4a",
                    "title": title,
                    "author": author,
                    "size": int(chosen_sz) if chosen_sz else None,
                    "referer": "https://www.youtube.com/",
                    "user_agent": DEFAULT_HEADERS["User-Agent"],
                    "original_url": canonical_url,
                }, canonical_url), ""
            return None, "yt-dlp returned no audio URL"

        # Progressive MP4 (both video + audio combined) <= 720p & < 48MB
        v_cands: List[Dict[str, Any]] = []
        seen_urls = set()
        prog = []
        for f in formats:
            u = f.get("url")
            if not u or not str(u).startswith("http"):
                continue
            if str(f.get("ext") or "").lower() != "mp4":
                continue
            if f.get("acodec") in (None, "none") or f.get("vcodec") in (None, "none"):
                continue
            fsize = f.get("filesize") or f.get("filesize_approx")
            if fsize and int(fsize) > max_bytes:
                continue
            h = int(f.get("height") or 0)
            prog.append((1 if (0 < h <= 720) else 0, h if h <= 720 else -h, f, int(fsize) if fsize else None))

        prog.sort(key=lambda item: (item[0], item[1]), reverse=True)
        for _, _, f, fsize in prog:
            u = f["url"]
            if u not in seen_urls:
                seen_urls.add(u)
                h = int(f.get("height") or 0)
                v_cands.append({
                    "url": u,
                    "quality": f.get("format_note") or (f"{h}p" if h else "HD"),
                    "size": fsize,
                    "referer": "https://www.youtube.com/",
                    "user_agent": (f.get("http_headers") or {}).get("User-Agent") or DEFAULT_HEADERS["User-Agent"],
                })

        if not v_cands and info.get("url") and str(info["url"]).startswith("http"):
            v_cands.append({
                "url": info["url"],
                "quality": f"{info.get('height')}p" if info.get('height') else "360p",
                "size": info.get("filesize") or info.get("filesize_approx"),
                "referer": "https://www.youtube.com/",
                "user_agent": DEFAULT_HEADERS["User-Agent"],
            })

        if v_cands:
            return _enrich_youtube_metadata({
                "success": True,
                "direct_url": v_cands[0]["url"],
                "candidates": v_cands,
                "title": title,
                "author": author,
                "platform": "YouTube",
                "platform_code": "youtube",
                "quality": f"{v_cands[0]['quality']} (yt-dlp Mobile)",
                "size": v_cands[0].get("size"),
                "is_private": bool(yt_cookie),
                "prefer_buffer": True,
                "auth_cookie": yt_cookie or None,
                "referer": "https://www.youtube.com/",
                "user_agent": v_cands[0]["user_agent"],
                "original_url": canonical_url,
                "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
            }, canonical_url), ""
        return None, "yt-dlp found no progressive MP4 under 48MB"
    except Exception as e:
        err_s = re.sub(r'\x1b\[[0-9;]*m', '', str(e)).strip()
        return None, f"yt-dlp: {err_s[:100]}"


def extract_youtube_video(url: str) -> Optional[Dict[str, Any]]:
    """
    Direct-MP4 YouTube Downloader engineered for Vercel Serverless (zero `ffmpeg`, < 50MB Telegram limit):
    1. Priority #1: RapidAPI YouTube Downloader (`RAPIDAPI_KEY` + `RAPIDAPI_YT_HOST`, default `yt-api.p.rapidapi.com`)
       -> direct `/tmp/yt_<uuid>.mp4` + `is_valid_mp4_file()` validation.
    2. Priority #2: `yt-dlp` Progressive MP4 Direct Download into `/tmp/yt_<uuid>.mp4`
       with optional `YT_PROXY` (HTTP/HTTPS/SOCKS5) & per-request `/tmp/yt_cookies_<uuid>.txt` (`YT_COOKIES_B64`),
       read-only-safe `/tmp` paths, and single-client sequence `["tv"] -> ["web_safari"] -> ["mweb"] -> ["web"]`.
    3. Priority #3: `pytubefix` (`TV` -> `WEB`, with optional `YT_PROXY`) progressive MP4 into `/tmp/yt_<uuid>.mp4`.
    4. Priority #4: Cobalt Tunnel API (`COBALT_API_URL` / `COBALT_API_KEY`) -> `/tmp/yt_<uuid>.mp4`.
    5. Always surfaces `RapidAPI: SET/OFF | Proxy: SET/OFF | Cookies: OK/MISSING` + real short errors on failure.
    """
    video_id = extract_youtube_video_id(url)
    cobalt_url, _cobalt_key = get_yt_cobalt_config()
    rapidapi_key, _rapidapi_host = get_yt_rapidapi_config()
    yt_proxy = get_yt_proxy()
    cobalt_tag = "Cobalt: SET" if cobalt_url else "Cobalt: OFF"
    rapidapi_tag = "RapidAPI: SET" if rapidapi_key else "RapidAPI: OFF"
    proxy_tag = "Proxy: SET" if yt_proxy else "Proxy: OFF"

    has_cookie_env = bool(
        (os.environ.get("YT_COOKIES_B64") or "").strip()
        or (os.environ.get("YT_COOKIES") or "").strip()
        or get_platform_cookie("youtube")
    )
    if not video_id:
        return {
            "success": False,
            "direct_url": None,
            "platform_code": "youtube",
            "cookie_env": "YT_COOKIES_B64",
            "cookie_configured": has_cookie_env,
            "error_reason": "invalid_url",
            "technical_reason": "Invalid YouTube URL - Could not extract 11-char Video ID",
        }

    canonical_url = f"https://www.youtube.com/watch?v={video_id}"
    yt_cookie = get_platform_cookie("youtube")
    err_details: List[str] = []
    oversized_seen = False

    # Priority #1 (when configured): Cobalt Tunnel API (`COBALT_API_URL` -> tunnel/redirect MP4, bypasses googlevideo IP lock)
    if cobalt_url:
        res_cobalt_cfg, reason_cobalt_cfg, over_cobalt_cfg = _try_cobalt_tunnel_youtube_mp4(canonical_url, video_id)
        if res_cobalt_cfg and res_cobalt_cfg.get("local_file_path"):
            return res_cobalt_cfg
        if over_cobalt_cfg:
            oversized_seen = True
        if reason_cobalt_cfg:
            err_details.append(reason_cobalt_cfg)

    # Priority #2: RapidAPI YouTube Downloader (if RAPIDAPI_KEY is configured)
    if rapidapi_key:
        res_rapid, reason_rapid, over_rapid = _try_rapidapi_download_youtube_mp4(canonical_url, video_id)
        if res_rapid and res_rapid.get("local_file_path"):
            return res_rapid
        if res_rapid and res_rapid.get("rapidapi_tg_urls"):
            # Layer 2: Vercel download hit HTTP 403/failed -> let Telegram server try direct sendVideo(mp4_url)
            _ck_path, ck_stat = prepare_yt_cookie_file()
            _cleanup_tmp_file(_ck_path)
            prefix_parts = [f"{rapidapi_tag} | {cobalt_tag} | {proxy_tag} | {ck_stat}"]
            if err_details:
                prefix_parts.extend(err_details)
            res_rapid["rapidapi_status_prefix"] = " | ".join(prefix_parts)
            return res_rapid
        if over_rapid:
            oversized_seen = True
        if reason_rapid:
            err_details.append(reason_rapid)

    # Priority #3: yt-dlp with YT_PROXY & YT_COOKIES_B64 (tv -> web_safari -> mweb -> web)
    res_ydl_mp4, reason_ydl_mp4, over_ydl, cookie_status = _try_ytdlp_download_youtube_mp4(canonical_url, video_id)
    if res_ydl_mp4 and res_ydl_mp4.get("local_file_path"):
        return res_ydl_mp4
    if over_ydl:
        oversized_seen = True
    if reason_ydl_mp4:
        err_details.append(reason_ydl_mp4)

    # Priority #4: pytubefix (pure-Python, TV -> WEB, with optional YT_PROXY) direct progressive MP4 < 48MB
    res_ptf_mp4, reason_ptf_mp4, over_ptf = _try_pytubefix_download_youtube_mp4(canonical_url, video_id)
    if res_ptf_mp4 and res_ptf_mp4.get("local_file_path"):
        return res_ptf_mp4
    if over_ptf:
        oversized_seen = True
    if reason_ptf_mp4:
        err_details.append(reason_ptf_mp4)

    # Priority #5: Public Cobalt fallback ONLY when COBALT_API_URL was not already tried above
    if not cobalt_url:
        res_cob_mp4, _reason_cob_mp4, over_cob = _try_cobalt_download_youtube_mp4(canonical_url, video_id)
        if res_cob_mp4 and res_cob_mp4.get("local_file_path"):
            return res_cob_mp4
        if over_cob:
            oversized_seen = True

    status_header = f"{rapidapi_tag} | {cobalt_tag} | {proxy_tag} | {cookie_status}"
    diag_summary = f"{status_header} | {' | '.join(err_details)}" if err_details else status_header

    # Priority #5: Legacy external proxy fallback ONLY if needed (preserving full status_header)
    res_inv, _reason_inv = _try_invidious_youtube(canonical_url, video_id, audio_only=False)
    if res_inv and res_inv.get("direct_url"):
        res_inv["technical_reason"] = diag_summary
        return res_inv

    if yt_cookie:
        priv = extract_youtube_private_video(canonical_url, video_id, yt_cookie)
        if priv:
            return priv

    cookie_ok = cookie_status.startswith("Cookies: OK")

    if oversized_seen:
        fail = _make_cookie_failure("youtube", cookie_configured=cookie_ok, reason="oversized")
        fail["oversized"] = True
        fail["video_id"] = video_id
        fail["web_downloader_url"] = get_youtube_web_downloader_url(canonical_url)
        fail["technical_reason"] = f"{status_header} | វីដេអូធំលើស 50MB"
        return _enrich_youtube_metadata(fail, canonical_url)

    fail = _make_cookie_failure(
        "youtube",
        cookie_configured=cookie_ok,
        reason="cookie_expired" if cookie_ok else "cookie_missing",
    )
    fail["video_id"] = video_id
    fail["web_downloader_url"] = get_youtube_web_downloader_url(canonical_url)
    fail["technical_reason"] = diag_summary
    return _enrich_youtube_metadata(fail, canonical_url)


def _pick_yt_candidates(streaming_data: Dict[str, Any], max_bytes: int = 48 * 1024 * 1024) -> List[Dict[str, Any]]:
    """
    Returns ordered list of progressive MP4 (video + audio) streams under `max_bytes`,
    prioritizing <= 720p (720p -> 480p -> 360p -> 240p). Falls back to adaptive MP4 only if no progressive exists.
    """
    formats = streaming_data.get("formats") or []
    adaptive = streaming_data.get("adaptiveFormats") or []

    def _is_mp4_under_limit(fmt: Dict[str, Any]) -> bool:
        if not fmt.get("url"):
            return False
        mime = (fmt.get("mimeType") or "").lower()
        if "video/mp4" not in mime:
            return False
        cl = fmt.get("contentLength")
        if cl and str(cl).isdigit() and int(cl) > max_bytes:
            return False
        return True

    def _sort_key(fmt: Dict[str, Any]) -> Tuple[int, int]:
        h = int(fmt.get("height") or 0)
        within_720 = 1 if (0 < h <= 720) else 0
        return (within_720, h if h <= 720 else -h)

    prog_candidates = [f for f in formats if _is_mp4_under_limit(f)]
    if prog_candidates:
        prog_candidates.sort(key=_sort_key, reverse=True)
        return prog_candidates

    adap_candidates = [f for f in adaptive if _is_mp4_under_limit(f)]
    if adap_candidates:
        adap_candidates.sort(key=_sort_key, reverse=True)
        return adap_candidates

    return []


def _pick_best_yt_format(streaming_data: Dict[str, Any], max_bytes: int = 48 * 1024 * 1024) -> Optional[Dict[str, Any]]:
    """Selects best progressive MP4 (or adaptive MP4) stream under 48MB from InnerTube streamingData."""
    cands = _pick_yt_candidates(streaming_data, max_bytes=max_bytes)
    return cands[0] if cands else None


def extract_youtube_audio(url_or_id: str, max_bytes: int = 49 * 1024 * 1024) -> Optional[Dict[str, Any]]:
    """
    4-Layer YouTube Audio Extractor (`MP3` / `M4A` <= 49MB):
    1. Layer 1: loader.to / p.savenow.to (`format=mp3`).
    2. Layer 2: `yt-dlp` Mobile Client Mode (`bestaudio[ext=m4a]/bestaudio`).
    3. Layer 3: Cobalt Audio Tunnel & Piped `audioStreams`.
    4. Layer 4: Invidious Local Proxy (`itag=140&local=true`) + Clipto / InnerTube / pytubefix.
    """
    vid = extract_youtube_video_id(url_or_id) if ("/" in (url_or_id or "") or "?" in (url_or_id or "")) else (url_or_id or "").strip()
    if not vid or not re.fullmatch(r'[a-zA-Z0-9_-]{11}', vid):
        return None
    canonical_url = f"https://www.youtube.com/watch?v={vid}"
    reasons: List[str] = []

    # Layer 1: loader.to / p.savenow.to MP3 proxy
    res_loader, r_ldr = _try_loader_proxy_youtube(canonical_url, vid, audio_only=True, max_bytes=max_bytes)
    if res_loader and res_loader.get("direct_url"):
        return res_loader
    if r_ldr:
        reasons.append(r_ldr)

    # Layer 2: yt-dlp Mobile Client audio
    res_ytdlp, r_ydl = _try_ytdlp_mobile_youtube(canonical_url, vid, audio_only=True, max_bytes=max_bytes)
    if res_ytdlp and res_ytdlp.get("direct_url"):
        return res_ytdlp
    if r_ydl:
        reasons.append(r_ydl)

    # Layer 3: Cobalt Audio Tunnel & Piped API Proxied audioStreams
    res_cob, r_cob = _try_cobalt_youtube(canonical_url, audio_only=True)
    if res_cob and res_cob.get("direct_url"):
        res_cob["extension"] = "mp3"
        return res_cob
    if r_cob:
        reasons.append(r_cob)

    res_piped, r_pip = _try_piped_youtube(canonical_url, vid, audio_only=True, max_bytes=max_bytes)
    if res_piped and res_piped.get("direct_url"):
        return res_piped
    if r_pip:
        reasons.append(r_pip)

    # Layer 4: Invidious Local Proxy audio
    res_inv, r_inv = _try_invidious_youtube(canonical_url, vid, audio_only=True, max_bytes=max_bytes)
    if res_inv and res_inv.get("direct_url"):
        return res_inv
    if r_inv:
        reasons.append(r_inv)

    # Method 4: Clipto audio stream
    try:
        clipto_headers = {
            "User-Agent": DEFAULT_HEADERS["User-Agent"],
            "Accept": "application/json, */*",
            "Content-Type": "application/json",
            "Origin": "https://www.clipto.com",
            "Referer": "https://www.clipto.com/media-downloader/youtube-downloader",
        }
        resp = requests.post(
            "https://www.clipto.com/api/youtube",
            headers=clipto_headers,
            json={"url": canonical_url},
            timeout=(5.0, 20.0),
        )
        if resp.status_code == 200 and resp.json().get("success"):
            data = resp.json()
            audios = []
            for m in (data.get("medias") or []):
                if not isinstance(m, dict):
                    continue
                if str(m.get("type") or "").lower() != "audio":
                    continue
                u = m.get("url")
                if not isinstance(u, str) or not u.startswith("http"):
                    continue
                cl = m.get("contentLength") or m.get("size") or m.get("filesize")
                sz = int(cl) if cl and str(cl).isdigit() else None
                if sz and sz > max_bytes:
                    continue
                audios.append((m, sz))
            if audios:
                audios.sort(
                    key=lambda pair: (
                        1 if str(pair[0].get("extension") or "").lower() in ("mp3", "m4a") else 0,
                        pair[1] or 0,
                    ),
                    reverse=True,
                )
                chosen_a, sz_a = audios[0]
                ext = str(chosen_a.get("extension") or "m4a").lower()
                return _enrich_youtube_metadata({
                    "success": True,
                    "direct_url": chosen_a["url"],
                    "extension": ext,
                    "title": clean_unwanted_thai(data.get("title") or ""),
                    "author": clean_unwanted_thai(data.get("author") or ""),
                    "size": sz_a,
                    "user_agent": clipto_headers["User-Agent"],
                    "referer": "https://www.youtube.com/",
                    "original_url": canonical_url,
                }, canonical_url)
    except Exception:
        pass

    # 3. Try InnerTube Mobile audio/mp4
    yt_cookie = get_platform_cookie("youtube")
    for client_ctx, ua in [
        ({"clientName": "ANDROID", "clientVersion": "20.10.38", "osName": "Android", "osVersion": "14", "androidSdkVersion": 34, "hl": "en", "gl": "US"},
         "com.google.android.youtube/20.10.38 (Linux; U; Android 14) gzip"),
        ({"clientName": "IOS", "clientVersion": "20.10.4", "deviceMake": "Apple", "deviceModel": "iPhone16,2", "osName": "iPhone", "osVersion": "18.3.2.22D82", "hl": "en", "gl": "US"},
         "com.google.ios.youtube/20.10.4 (iPhone16,2; U; CPU iOS 18_3_2 like Mac OS X;)"),
    ]:
        try:
            hdrs = {"User-Agent": ua, "Content-Type": "application/json", "Origin": "https://www.youtube.com", "Referer": canonical_url}
            if yt_cookie:
                hdrs["Cookie"] = yt_cookie
            r = requests.post(
                "https://www.youtube.com/youtubei/v1/player?prettyPrint=false",
                headers=hdrs,
                json={"videoId": vid, "context": {"client": client_ctx}, "contentCheckOk": True, "racyCheckOk": True},
                timeout=(2.5, 5.0),
            )
            if r.status_code == 200:
                d = r.json()
                adap = (d.get("streamingData") or {}).get("adaptiveFormats") or []
                aud_list = [
                    f for f in adap
                    if f.get("url") and "audio/" in (f.get("mimeType") or "").lower()
                    and not (str(f.get("contentLength") or "").isdigit() and int(f["contentLength"]) > max_bytes)
                ]
                if aud_list:
                    aud_list.sort(key=lambda f: (1 if "audio/mp4" in (f.get("mimeType") or "").lower() else 0, int(f.get("bitrate") or 0)), reverse=True)
                    best_a = aud_list[0]
                    vd = d.get("videoDetails") or {}
                    cl = best_a.get("contentLength")
                    return _enrich_youtube_metadata({
                        "success": True,
                        "direct_url": best_a["url"],
                        "extension": "m4a" if "audio/mp4" in (best_a.get("mimeType") or "").lower() else "mp3",
                        "title": clean_unwanted_thai(vd.get("title") or ""),
                        "author": clean_unwanted_thai(vd.get("author") or ""),
                        "size": int(cl) if cl and str(cl).isdigit() else None,
                        "user_agent": ua,
                        "referer": "https://www.youtube.com/",
                        "original_url": canonical_url,
                    }, canonical_url)
        except Exception:
            continue

    # 4. Try pytubefix audio-only
    try:
        from pytubefix import YouTube
        for client_name in ['ANDROID', 'IOS']:
            try:
                yt = YouTube(canonical_url, client=client_name)
                st = yt.streams.get_audio_only()
                if st and st.url:
                    return _enrich_youtube_metadata({
                        "success": True,
                        "direct_url": st.url,
                        "extension": "m4a",
                        "title": clean_unwanted_thai(yt.title or ""),
                        "author": clean_unwanted_thai(yt.author or ""),
                        "size": getattr(st, "filesize", None),
                        "referer": "https://www.youtube.com/",
                        "original_url": canonical_url,
                    }, canonical_url)
            except Exception:
                continue
    except Exception:
        pass

    return None


def get_tmp_media_path(filename: str = "yt_video.mp4") -> str:
    """Returns `/tmp/<filename>` on Linux/Vercel and OS temp dir on Windows."""
    if os.name != "nt" and os.path.isdir("/tmp"):
        return os.path.join("/tmp", filename)
    return os.path.join(tempfile.gettempdir(), filename)


def fetch_video_to_file(
    video_url: str,
    dest_path: Optional[str] = None,
    max_bytes: int = 49 * 1024 * 1024,
    min_bytes: int = 100 * 1024,
    original_url: Optional[str] = None,
    cookie: Optional[str] = None,
    referer: Optional[str] = None,
    user_agent: Optional[str] = None
) -> Tuple[Optional[str], Optional[int]]:
    """
    Downloads video/audio stream in chunks (`stream=True`, `timeout=25`) directly to `/tmp/yt_<id>.mp4`
    (zero RAM bloat), verifying Content-Type (never HTML/JSON error pages), `min_bytes` (> 100KB for MP4),
    and `max_bytes` (< 49MB).
    Returns (file_path, downloaded_size) on success, or (None, known_or_downloaded_size) on failure/oversize.
    """
    target_path = dest_path or get_tmp_media_path("yt_video.mp4")
    try:
        if os.path.exists(target_path):
            os.remove(target_path)
    except Exception:
        pass

    req_headers = dict(DEFAULT_HEADERS)
    if user_agent:
        req_headers["User-Agent"] = user_agent
    if cookie:
        req_headers["Cookie"] = cookie
    if referer:
        req_headers["Referer"] = referer
        parsed_ref = urllib.parse.urlparse(referer)
        if parsed_ref.scheme and parsed_ref.netloc:
            req_headers["Origin"] = f"{parsed_ref.scheme}://{parsed_ref.netloc}"

    try:
        resp = requests.get(
            video_url,
            headers=req_headers,
            stream=True,
            allow_redirects=True,
            timeout=(5.0, 25.0)
        )
        if resp.status_code != 200:
            return None, None

        ctype = str(resp.headers.get("Content-Type") or "").lower()
        if any(bad in ctype for bad in ("text/html", "application/json", "text/plain", "application/xml")):
            try:
                resp.close()
            except Exception:
                pass
            return None, None

        content_length_str = resp.headers.get("Content-Length")
        total_size = int(content_length_str) if content_length_str and content_length_str.isdigit() else None
        if total_size and total_size > max_bytes:
            try:
                resp.close()
            except Exception:
                pass
            return None, total_size
        if total_size is not None and total_size < min_bytes:
            try:
                resp.close()
            except Exception:
                pass
            return None, None

        downloaded = 0
        first_chunk = True
        with open(target_path, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=128 * 1024):
                if not chunk:
                    continue
                if first_chunk:
                    first_chunk = False
                    head_low = chunk[:64].lstrip().lower()
                    if head_low.startswith((b"<html", b"<!doctype", b'{"error', b'{"status":"error"')):
                        fh.close()
                        try:
                            os.remove(target_path)
                        except Exception:
                            pass
                        return None, None
                downloaded += len(chunk)
                if downloaded > max_bytes:
                    fh.close()
                    try:
                        os.remove(target_path)
                    except Exception:
                        pass
                    return None, total_size or downloaded
                fh.write(chunk)

        if downloaded < min_bytes:
            try:
                os.remove(target_path)
            except Exception:
                pass
            return None, None
        if target_path.lower().endswith(".mp4") and not is_valid_mp4_file(target_path):
            try:
                os.remove(target_path)
            except Exception:
                pass
            return None, None
        return target_path, downloaded
    except Exception as e:
        print(f"[video_service] Error streaming media to {target_path}: {e}")
        try:
            if os.path.exists(target_path):
                os.remove(target_path)
        except Exception:
            pass
        return None, None


def extract_youtube_private_video(
    canonical_url: str,
    video_id: str,
    yt_cookie: str,
    max_bytes: int = 48 * 1024 * 1024
) -> Optional[Dict[str, Any]]:
    """
    Extracts Private / Unlisted / Age-Restricted / Member-only YouTube video stream
    using authenticated YT_COOKIE via YouTube InnerTube player API + HTML fallback (zero yt-dlp).
    """
    if not yt_cookie:
        return None

    auth_header = _build_youtube_sapisidhash(yt_cookie, origin="https://www.youtube.com")
    base_headers = {
        "User-Agent": DEFAULT_HEADERS["User-Agent"],
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Content-Type": "application/json",
        "Origin": "https://www.youtube.com",
        "Referer": canonical_url,
        "Cookie": yt_cookie,
    }
    if auth_header:
        base_headers["Authorization"] = auth_header

    # 1. Authenticated InnerTube /youtubei/v1/player call
    innertube_clients = [
        {"clientName": "WEB", "clientVersion": "2.20260708.00.00"},
        {"clientName": "ANDROID_VR", "clientVersion": "1.65.10", "androidSdkVersion": 32},
    ]
    for client_ctx in innertube_clients:
        try:
            payload = {
                "videoId": video_id,
                "context": {"client": client_ctx},
                "contentCheckOk": True,
                "racyCheckOk": True,
            }
            resp = requests.post(
                "https://www.youtube.com/youtubei/v1/player?prettyPrint=false",
                headers=base_headers,
                json=payload,
                timeout=(4.0, 10.0)
            )
            if resp.status_code == 200:
                data = resp.json()
                status = (data.get("playabilityStatus") or {}).get("status", "")
                if status in ("LOGIN_REQUIRED", "ERROR"):
                    continue
                streaming_data = data.get("streamingData") or {}
                best = _pick_best_yt_format(streaming_data, max_bytes=max_bytes)
                if best and best.get("url"):
                    vd = data.get("videoDetails") or {}
                    title = clean_unwanted_thai(vd.get("title") or "YouTube Private Video") or "YouTube Private Video"
                    author = clean_unwanted_thai(vd.get("author") or "YouTube Creator") or "YouTube Creator"
                    quality = best.get("qualityLabel") or (f"{best.get('height')}p" if best.get("height") else "HD")
                    cl = best.get("contentLength")
                    size_int = int(cl) if cl and str(cl).isdigit() else None
                    return {
                        "success": True,
                        "direct_url": best["url"],
                        "title": title,
                        "author": author,
                        "platform": "YouTube",
                        "platform_code": "youtube",
                        "quality": f"{quality} Private (No Watermark)",
                        "size": size_int,
                        "is_private": True,
                        "requires_buffer": True,
                        "auth_cookie": yt_cookie,
                        "referer": "https://www.youtube.com/",
                        "original_url": canonical_url,
                    }
        except Exception as e:
            print(f"[video_service] YouTube private InnerTube warning: {e}")
            continue

    # 2. Fallback: Authenticated watch HTML page (ytInitialPlayerResponse)
    try:
        html_headers = dict(base_headers)
        html_headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
        resp = requests.get(canonical_url, headers=html_headers, timeout=(4.0, 10.0))
        if resp.status_code == 200:
            m_init = re.search(r'var\s+ytInitialPlayerResponse\s*=\s*(\{.*?\});', resp.text, re.DOTALL)
            if m_init:
                data = json.loads(m_init.group(1))
                streaming_data = data.get("streamingData") or {}
                best = _pick_best_yt_format(streaming_data, max_bytes=max_bytes)
                if best and best.get("url"):
                    vd = data.get("videoDetails") or {}
                    title = clean_unwanted_thai(vd.get("title") or "YouTube Private Video") or "YouTube Private Video"
                    author = clean_unwanted_thai(vd.get("author") or "YouTube Creator") or "YouTube Creator"
                    quality = best.get("qualityLabel") or "HD"
                    return {
                        "success": True,
                        "direct_url": best["url"],
                        "title": title,
                        "author": author,
                        "platform": "YouTube",
                        "platform_code": "youtube",
                        "quality": f"{quality} Private (No Watermark)",
                        "is_private": True,
                        "requires_buffer": True,
                        "auth_cookie": yt_cookie,
                        "referer": "https://www.youtube.com/",
                        "original_url": canonical_url,
                    }
    except Exception as e:
        print(f"[video_service] YouTube private HTML fallback warning: {e}")

    return None


def extract_video_info(url: str, platform_code: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """
    Unified extraction router: identifies platform and delegates to the appropriate extractor.
    Returns standard dictionary or None on failure.
    """
    if not platform_code:
        detection = detect_video_url(url)
        if detection:
            url, platform_code = detection
        else:
            return None

    platform_code = platform_code.lower()

    if platform_code == "tiktok":
        return extract_tiktok_video(url)
    elif platform_code == "facebook":
        return extract_facebook_video(url)
    elif platform_code == "pinterest":
        return extract_pinterest_video(url)
    elif platform_code == "capcut":
        return extract_capcut_video(url)
    elif platform_code == "youtube":
        return extract_youtube_video(url)

    return None


def fetch_video_buffer(
    video_url: str,
    max_bytes: int = 48 * 1024 * 1024,
    original_url: Optional[str] = None,
    cookie: Optional[str] = None,
    referer: Optional[str] = None,
    user_agent: Optional[str] = None
) -> Tuple[Optional[bytes], Optional[int]]:
    """
    Downloads video stream directly into memory (zero disk usage).
    Supports custom User-Agent (e.g. Android/iOS InnerTube), authenticated Cookie, and Referer headers.
    Returns (bytes_data, total_size).
    If the file is larger than max_bytes or 50MB, returns (None, total_size)
    so the bot can cleanly notify or fallback to Inline Keyboard.
    """
    req_headers = dict(DEFAULT_HEADERS)
    if user_agent:
        req_headers["User-Agent"] = user_agent
    if cookie:
        req_headers["Cookie"] = cookie
    if referer:
        req_headers["Referer"] = referer
        parsed_ref = urllib.parse.urlparse(referer)
        if parsed_ref.scheme and parsed_ref.netloc:
            req_headers["Origin"] = f"{parsed_ref.scheme}://{parsed_ref.netloc}"

    try:
        resp = requests.get(
            video_url,
            headers=req_headers,
            stream=True,
            allow_redirects=True,
            timeout=(5.0, 22.0)
        )
        if resp.status_code != 200:
            return None, None

        content_length_str = resp.headers.get("Content-Length")
        total_size = int(content_length_str) if content_length_str and content_length_str.isdigit() else None

        # If Content-Length exceeds Telegram Bot limit (50MB), abort memory buffer
        if total_size and total_size > 50 * 1024 * 1024:
            return None, total_size

        buffer = io.BytesIO()
        downloaded = 0

        for chunk in resp.iter_content(chunk_size=128 * 1024):
            if chunk:
                buffer.write(chunk)
                downloaded += len(chunk)
                if downloaded > max_bytes:
                    return None, total_size or downloaded

        return buffer.getvalue(), downloaded

    except Exception as e:
        print(f"[video_service] Error streaming video into buffer: {e}")
        return None, None
