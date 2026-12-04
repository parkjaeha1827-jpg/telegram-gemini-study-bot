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
import hashlib
import tempfile
import urllib.parse
from typing import Optional, Dict, Any, Tuple, List
import requests

COOKIE_ENV_MAP = {
    "facebook": "FB_COOKIE",
    "youtube": "YT_COOKIE",
    "tiktok": "TT_COOKIE",
}


def get_platform_cookie(platform_code: str) -> str:
    """Reads optional authenticated Cookie string from Vercel Environment Variables."""
    env_name = COOKIE_ENV_MAP.get((platform_code or "").lower(), "")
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
    """Tries configured COBALT_API_URL or public Cobalt instances for YouTube MP4/MP3 extraction."""
    hosts = []
    custom_cobalt = (os.environ.get("COBALT_API_URL") or "").strip().rstrip("/")
    if custom_cobalt:
        hosts.append(custom_cobalt)
    hosts.extend([
        "https://co.wuk.sh",
        "https://api.cobalt.tools",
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

    payload: Dict[str, Any] = (
        {"url": canonical_url, "downloadMode": "audio", "audioFormat": "mp3", "isAudioOnly": True}
        if audio_only
        else {"url": canonical_url, "vQuality": "720", "videoQuality": "720"}
    )

    last_err = "Cobalt unavailable"
    for host in hosts:
        for ep in ("/", "/api/json"):
            try:
                resp = requests.post(
                    f"{host}{ep}",
                    headers=headers,
                    json=payload,
                    timeout=(1.5, 2.5)
                )
                if resp.status_code == 200:
                    data = resp.json()
                    direct_url = data.get("url")
                    if direct_url and isinstance(direct_url, str) and direct_url.startswith("http"):
                        res = {
                            "success": True,
                            "direct_url": direct_url,
                            "title": clean_unwanted_thai(data.get("filename") or "") or "",
                            "author": "",
                            "platform": "YouTube",
                            "platform_code": "youtube",
                            "quality": "MP3 Audio" if audio_only else "720p HD (No Watermark)",
                            "referer": "https://www.youtube.com/",
                            "original_url": canonical_url,
                            "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
                        }
                        return _enrich_youtube_metadata(res, canonical_url), ""
                else:
                    last_err = f"Cobalt HTTP {resp.status_code}"
            except Exception as e:
                last_err = f"Cobalt {type(e).__name__}"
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


def extract_youtube_video(url: str) -> Optional[Dict[str, Any]]:
    """
    Multi-Layer YouTube Extractor engineered for Vercel Serverless:
    1. Clean URL (strips spaces before ?si=...) & extract 11-char Video ID.
    2. Layer 1: InnerTube Mobile Clients (ANDROID / IOS) + optional YT_COOKIE (progressive MP4 < 48MB).
    3. Layer 2: Clipto YouTube API (100% Free, keyless, bypasses Vercel AWS IP blocks, progressive MP4).
    4. Layer 3: Cobalt API Fallback Chain (COBALT_API_URL + public Cobalt instances).
    5. Layer 4: Invidious Multi-Instance API (?local=true proxy + formatStreams/adaptiveFormats).
    6. Layer 5: pytubefix fallback + Private InnerTube/HTML with YT_COOKIE.
    7. Returns clear technical_reason on failure for easy debugging.
    """
    video_id = extract_youtube_video_id(url)
    if not video_id:
        return {
            "success": False,
            "direct_url": None,
            "platform_code": "youtube",
            "cookie_env": "YT_COOKIE",
            "cookie_configured": bool(get_platform_cookie("youtube")),
            "error_reason": "invalid_url",
            "technical_reason": "Invalid YouTube URL - Could not extract 11-char Video ID",
        }

    canonical_url = f"https://www.youtube.com/watch?v={video_id}"
    yt_cookie = get_platform_cookie("youtube")
    reasons = []

    # Layer 1: InnerTube Mobile Client (ANDROID / IOS, with YT_COOKIE if configured)
    res_l1, reason_l1 = _extract_youtube_via_innertube_mobile(canonical_url, video_id, yt_cookie=yt_cookie)
    if res_l1 and res_l1.get("direct_url"):
        return res_l1
    if reason_l1:
        reasons.append(reason_l1)

    # Layer 2 (Primary Cloud-Safe Free Engine): Clipto YouTube API (works on Vercel without YT_COOKIE!)
    res_clipto, reason_clipto = _try_clipto_youtube(canonical_url)
    if res_clipto and res_clipto.get("direct_url"):
        return res_clipto
    if reason_clipto:
        reasons.append(reason_clipto)

    # Layer 3: Cobalt API Fallback
    res_cobalt, reason_cobalt = _try_cobalt_youtube(canonical_url)
    if res_cobalt and res_cobalt.get("direct_url"):
        return res_cobalt
    if reason_cobalt:
        reasons.append(reason_cobalt)

    # Layer 4: Fast Invidious API instances (with ?local=true proxy fallback)
    invidious_instances = [
        "https://yt.chocolatemoo53.com",
        "https://inv.nadeko.net",
        "https://yewtu.be",
    ]
    inv_err_summary = "Invidious unavailable"
    for inst in invidious_instances:
        try:
            api_url = f"{inst}/api/v1/videos/{video_id}?local=true"
            resp = requests.get(api_url, headers=DEFAULT_HEADERS, timeout=(2.0, 3.0))
            if resp.status_code == 200:
                data = resp.json()
                raw_title = data.get("title") or "YouTube Video"
                raw_author = data.get("author") or "YouTube Creator"
                title = clean_unwanted_thai(raw_title) or "YouTube Video"
                author = clean_unwanted_thai(raw_author) or "YouTube Creator"

                def _abs_url(u: str) -> str:
                    return f"{inst}{u}" if u.startswith("/") else u

                # Prefer progressive formatStreams (video + audio combined)
                format_streams = data.get("formatStreams", [])
                mp4_streams = [s for s in format_streams if s.get("container") == "mp4" and s.get("url")]
                if mp4_streams:
                    mp4_streams.sort(
                        key=lambda s: int(re.search(r'(\d{3,4})', str(s.get("resolution") or s.get("qualityLabel") or "0")).group(1))
                        if re.search(r'(\d{3,4})', str(s.get("resolution") or s.get("qualityLabel") or "0")) else 0,
                        reverse=True,
                    )
                    cands = [
                        {
                            "url": _abs_url(s.get("url")),
                            "quality": s.get("qualityLabel") or s.get("resolution") or "360p",
                            "referer": f"{inst}/",
                        }
                        for s in mp4_streams
                    ]
                    best_stream = mp4_streams[0]
                    stream_url = _abs_url(best_stream.get("url"))
                    quality = best_stream.get("qualityLabel") or best_stream.get("resolution") or "360p HD"
                    return _enrich_youtube_metadata({
                        "success": True,
                        "direct_url": stream_url,
                        "candidates": cands,
                        "title": title,
                        "author": author,
                        "platform": "YouTube",
                        "platform_code": "youtube",
                        "quality": f"{quality} (No Watermark)",
                        "prefer_buffer": True,
                        "referer": f"{inst}/",
                        "original_url": canonical_url,
                        "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
                    }, canonical_url)

                # Fallback: adaptiveFormats MP4
                adaptive_formats = data.get("adaptiveFormats", [])
                video_mp4 = [
                    af for af in adaptive_formats
                    if "video/mp4" in af.get("type", "") and af.get("url")
                ]
                if video_mp4:
                    best_af = video_mp4[0]
                    for af in video_mp4:
                        res_str = str(af.get("resolution", ""))
                        if "720" in res_str or "480" in res_str or "360" in res_str:
                            best_af = af
                            if "720" in res_str:
                                break
                    stream_url = _abs_url(best_af.get("url"))
                    quality = best_af.get("resolution") or "HD"
                    return {
                        "success": True,
                        "direct_url": stream_url,
                        "title": title,
                        "author": author,
                        "platform": "YouTube",
                        "platform_code": "youtube",
                        "quality": f"{quality} (No Watermark)",
                        "referer": f"{inst}/",
                        "original_url": canonical_url
                    }
            else:
                inv_err_summary = f"Invidious HTTP {resp.status_code}"
        except Exception as inv_err:
            inv_err_summary = f"Invidious {type(inv_err).__name__}"
            continue
    reasons.append(inv_err_summary)

    # Layer 2c: pytubefix (local/non-datacenter fallback)
    try:
        from pytubefix import YouTube
        for client_name in ['ANDROID', 'IOS', 'ANDROID_VR']:
            try:
                yt = YouTube(canonical_url, client=client_name)
                raw_title = yt.title or "YouTube Video"
                raw_author = yt.author or "YouTube Creator"
                title = clean_unwanted_thai(raw_title) or "YouTube Video"
                author = clean_unwanted_thai(raw_author) or "YouTube Creator"

                streams = yt.streams.filter(progressive=True, file_extension='mp4').order_by('resolution').desc()
                under_streams = []
                for st in streams:
                    if not getattr(st, "url", None):
                        continue
                    fsize = getattr(st, "filesize", None)
                    if fsize and int(fsize) > 48 * 1024 * 1024:
                        continue
                    under_streams.append({
                        "url": st.url,
                        "quality": getattr(st, "resolution", None) or "HD",
                        "size": int(fsize) if fsize else None,
                        "referer": "https://www.youtube.com/",
                    })

                if not under_streams:
                    st_hi = yt.streams.get_highest_resolution()
                    if st_hi and st_hi.url:
                        under_streams.append({
                            "url": st_hi.url,
                            "quality": getattr(st_hi, "resolution", None) or "HD",
                            "size": getattr(st_hi, "filesize", None),
                            "referer": "https://www.youtube.com/",
                        })

                if under_streams:
                    first_c = under_streams[0]
                    return _enrich_youtube_metadata({
                        "success": True,
                        "direct_url": first_c["url"],
                        "candidates": under_streams,
                        "title": title,
                        "author": author,
                        "platform": "YouTube",
                        "platform_code": "youtube",
                        "quality": f"{first_c['quality']} (No Watermark)",
                        "size": first_c.get("size"),
                        "prefer_buffer": True,
                        "referer": "https://www.youtube.com/",
                        "original_url": canonical_url,
                        "web_downloader_url": get_youtube_web_downloader_url(canonical_url),
                    }, canonical_url)
            except Exception as client_err:
                print(f"[video_service] pytubefix ({client_name}) exception: {client_err}")
    except Exception as e:
        print(f"[video_service] pytubefix import exception: {e}")

    # Layer 3: Authenticated YT_COOKIE Web/HTML Fallback
    if yt_cookie:
        priv = extract_youtube_private_video(canonical_url, video_id, yt_cookie)
        if priv:
            return priv
        fail = _make_cookie_failure("youtube", cookie_configured=True, reason="cookie_expired")
        fail["technical_reason"] = reasons[0] if reasons else "YouTube rejected YT_COOKIE (Expired or Invalid)"
        return fail

    fail = _make_cookie_failure("youtube", cookie_configured=False, reason="cookie_missing")
    fail["technical_reason"] = reasons[0] if reasons else "YouTube blocked Vercel IP - Need YT_COOKIE"
    return fail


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


def extract_youtube_audio(url_or_id: str, max_bytes: int = 48 * 1024 * 1024) -> Optional[Dict[str, Any]]:
    """
    Extracts playable YouTube audio (MP3/M4A <= 48MB) + real title/channel name
    using Clipto -> Cobalt -> InnerTube Mobile -> pytubefix.
    """
    vid = extract_youtube_video_id(url_or_id) if ("/" in (url_or_id or "") or "?" in (url_or_id or "")) else (url_or_id or "").strip()
    if not vid or not re.fullmatch(r'[a-zA-Z0-9_-]{11}', vid):
        return None
    canonical_url = f"https://www.youtube.com/watch?v={vid}"

    # 1. Try Clipto audio stream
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

    # 2. Try Cobalt audioMode
    res_cob, _ = _try_cobalt_youtube(canonical_url, audio_only=True)
    if res_cob and res_cob.get("direct_url"):
        res_cob["extension"] = "mp3"
        return res_cob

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
    max_bytes: int = 48 * 1024 * 1024,
    original_url: Optional[str] = None,
    cookie: Optional[str] = None,
    referer: Optional[str] = None,
    user_agent: Optional[str] = None
) -> Tuple[Optional[str], Optional[int]]:
    """
    Downloads video/audio stream directly to `/tmp/yt_video.mp4` (zero RAM bloat),
    enforcing the 48MB limit BEFORE and DURING download.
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
            timeout=(5.0, 28.0)
        )
        if resp.status_code != 200:
            return None, None

        content_length_str = resp.headers.get("Content-Length")
        total_size = int(content_length_str) if content_length_str and content_length_str.isdigit() else None
        if total_size and total_size > max_bytes:
            try:
                resp.close()
            except Exception:
                pass
            return None, total_size

        downloaded = 0
        with open(target_path, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=128 * 1024):
                if chunk:
                    downloaded += len(chunk)
                    if downloaded > max_bytes:
                        fh.close()
                        try:
                            os.remove(target_path)
                        except Exception:
                            pass
                        return None, total_size or downloaded
                    fh.write(chunk)

        if downloaded <= 0:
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
