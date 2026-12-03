"""
Ultra-Low Latency Shared HTTP Keep-Alive Session, ThreadPool, & Upstash Redis Pipeline
File: http_client.py

- Reuses persistent TLS Keep-Alive connections (`requests.Session` + `HTTPAdapter` pool)
  across Telegram API, Gemini API, and Upstash Redis REST API (saves ~200-300ms TLS handshake/req).
- Automatically honors `unittest.mock.patch("requests.get" / "requests.post" / "requests.patch")`
  so existing unit tests work seamlessly without modification.
- Provides `upstash_pipeline()` to batch multiple Redis reads/writes into 1 HTTP round-trip.
"""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional
import requests
from requests.adapters import HTTPAdapter

_ORIG_REQUESTS_GET = requests.get
_ORIG_REQUESTS_POST = requests.post
_ORIG_REQUESTS_PATCH = requests.patch

_SESSION_LOCK = threading.Lock()
_GLOBAL_SESSION: Optional[requests.Session] = None

# Warm shared worker pool for parallel `sendChatAction` + Redis read and simultaneous `sendMessage` + Redis save
SHARED_IO_POOL = ThreadPoolExecutor(max_workers=12, thread_name_prefix="bot_io")


def get_http_session() -> requests.Session:
    """Returns process-wide Keep-Alive `requests.Session` with connection pooling."""
    global _GLOBAL_SESSION
    if _GLOBAL_SESSION is None:
        with _SESSION_LOCK:
            if _GLOBAL_SESSION is None:
                sess = requests.Session()
                adapter = HTTPAdapter(pool_connections=24, pool_maxsize=32, max_retries=0)
                sess.mount("https://", adapter)
                sess.mount("http://", adapter)
                sess.headers.update({"Connection": "keep-alive"})
                _GLOBAL_SESSION = sess
    return _GLOBAL_SESSION


def is_requests_mocked() -> bool:
    """Detects whether `requests.get`/`post`/`patch` is currently patched by a unit test."""
    return (
        requests.get is not _ORIG_REQUESTS_GET
        or requests.post is not _ORIG_REQUESTS_POST
        or requests.patch is not _ORIG_REQUESTS_PATCH
        or hasattr(requests.get, "call_args")
        or hasattr(requests.post, "call_args")
        or hasattr(requests.patch, "call_args")
    )


def http_get(url: str, **kwargs: Any) -> requests.Response:
    """Performs HTTP GET via persistent Keep-Alive session (or `requests.get` when mocked)."""
    if requests.get is not _ORIG_REQUESTS_GET or hasattr(requests.get, "call_args"):
        return requests.get(url, **kwargs)
    return get_http_session().get(url, **kwargs)


def http_post(url: str, **kwargs: Any) -> requests.Response:
    """Performs HTTP POST via persistent Keep-Alive session (or `requests.post` when mocked)."""
    if requests.post is not _ORIG_REQUESTS_POST or hasattr(requests.post, "call_args"):
        return requests.post(url, **kwargs)
    return get_http_session().post(url, **kwargs)


def http_patch(url: str, **kwargs: Any) -> requests.Response:
    """Performs HTTP PATCH via persistent Keep-Alive session (or `requests.patch` when mocked)."""
    if requests.patch is not _ORIG_REQUESTS_PATCH or hasattr(requests.patch, "call_args"):
        return requests.patch(url, **kwargs)
    return get_http_session().patch(url, **kwargs)


def upstash_pipeline(
    kv_url: str,
    kv_token: str,
    commands: List[List[Any]],
    timeout: float = 2.5
) -> Optional[List[Any]]:
    """
    Executes multiple Upstash Redis / Vercel KV commands in a SINGLE HTTP request
    via `POST {kv_url}/pipeline` and returns the list of command results.
    """
    if not (kv_url and kv_token and commands):
        return None
    base = kv_url.rstrip("/")
    try:
        resp = http_post(
            f"{base}/pipeline",
            headers={
                "Authorization": f"Bearer {kv_token}",
                "Content-Type": "application/json; charset=utf-8",
            },
            data=json.dumps(commands, ensure_ascii=False).encode("utf-8"),
            timeout=timeout,
        )
        if resp.status_code == 200:
            body = resp.json()
            if isinstance(body, list):
                return [item.get("result") if isinstance(item, dict) else None for item in body]
    except Exception as e:
        print(f"[Upstash Pipeline Warning] {e}")
    return None
