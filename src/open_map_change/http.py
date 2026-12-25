"""Tiny stdlib HTTP helper with hard timeouts (never hangs)."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = float(os.environ.get("OMC_HTTP_TIMEOUT", "18"))  # seconds, kept within 15-20 s
USER_AGENT = "open-map-change-detector/0.4 (open-data map change research)"


class HttpError(RuntimeError):
    pass


def request(url: str, *, data: bytes | None = None, headers: dict | None = None,
            timeout: float = TIMEOUT, method: str | None = None) -> bytes:
    timeout = min(max(float(timeout), 1.0), 20.0)
    h = {"User-Agent": USER_AGENT}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise HttpError(f"HTTP {e.code} from {url}") from e
    except Exception as e:  # URLError, timeout, socket errors
        raise HttpError(f"{type(e).__name__}: {e} ({url})") from e


def get_json(url: str, params: dict | None = None, timeout: float = TIMEOUT):
    if params:
        url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    return json.loads(request(url, timeout=timeout).decode("utf-8"))


def post_json(url: str, payload: dict, timeout: float = TIMEOUT):
    body = json.dumps(payload).encode("utf-8")
    return json.loads(request(url, data=body, headers={"Content-Type": "application/json"},
                              timeout=timeout, method="POST").decode("utf-8"))


def post_form_json(url: str, form: dict, timeout: float = TIMEOUT):
    body = urllib.parse.urlencode(form).encode("utf-8")
    return json.loads(request(url, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"},
                              timeout=timeout, method="POST").decode("utf-8"))
