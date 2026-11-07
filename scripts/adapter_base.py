"""平台 adapter 基类：主流程只依赖这些方法。"""
from __future__ import annotations

import random
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import requests


class RateLimitError(RuntimeError):
    """平台返回 429；retry_after 是建议等待秒数（可能为 None）。"""

    def __init__(self, message: str, retry_after: float | None = None, status_code: int = 429):
        super().__init__(message)
        self.retry_after = retry_after
        self.status_code = status_code


class HttpError(RuntimeError):
    def __init__(self, message: str, status_code: int = 0, payload: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload


def parse_retry_after(value: Any) -> float | None:
    """解析 Retry-After：秒数或 HTTP 日期；无法解析返回 None。"""
    if value is None or value == "":
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        pass
    try:
        dt = parsedate_to_datetime(str(value))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None


def backoff_delay(
    attempt: int,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    retry_after: float | None = None,
) -> float:
    """优先遵守 Retry-After，否则指数退避 + 少量 jitter。attempt 从 0 开始。"""
    if retry_after is not None:
        return min(max_delay, max(0.0, retry_after))
    delay = min(max_delay, max(0.0, base_delay) * (2 ** max(0, attempt)))
    return delay + random.uniform(0.0, delay * 0.25)


def request_with_retry(
    session: requests.Session,
    method: str,
    url: str,
    *,
    max_retries: int = 4,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    retry_statuses: tuple[int, ...] = (429, 500, 502, 503, 504),
    retry_methods: tuple[str, ...] = ("GET", "HEAD", "OPTIONS"),
    **kwargs: Any,
) -> requests.Response:
    """只对幂等方法自动重试；POST 遇到 429/5xx 直接抛错，避免重复提交。

    返回非重试状态码的 Response；重试耗尽后：
    - 429 -> RateLimitError
    - 5xx -> HttpError
    """
    method = method.upper()
    retryable = method in retry_methods
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            resp = session.request(method, url, **kwargs)
        except requests.RequestException as exc:
            last_exc = exc
            if not retryable or attempt >= max_retries:
                raise HttpError(
                    f"网络请求失败: {type(exc).__name__}: {exc}",
                    status_code=0,
                ) from exc
            time.sleep(backoff_delay(attempt, base_delay, max_delay))
            continue

        if resp.status_code not in retry_statuses:
            return resp

        retry_after = parse_retry_after(resp.headers.get("Retry-After"))
        if not retryable or attempt >= max_retries:
            resp.close()
            if resp.status_code == 429:
                raise RateLimitError(
                    f"429 限流: {method} {url}",
                    retry_after=retry_after,
                    status_code=429,
                )
            raise HttpError(
                f"平台 HTTP {resp.status_code}: {method} {url}",
                status_code=resp.status_code,
            )

        resp.close()
        time.sleep(backoff_delay(attempt, base_delay, max_delay, retry_after))

    raise last_exc or RuntimeError(f"请求失败: {method} {url}")


class BaseAdapter:
    name = "base"
    supports_targets = False
    flag_key = "flag"

    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg
        self.platform = cfg.get("platform", {})

    # ---- required ----
    def list_challenges(self, page: int = 1, page_size: int | None = None, **filters) -> dict:
        """返回 {"data":[统一 Challenge], "pagination":{...}}。"""
        raise NotImplementedError

    def challenge_detail(self, cid: str) -> dict:
        """返回统一 detail（description/files/solved/has_container）。"""
        raise NotImplementedError

    def submit_request(self, cid: str, flag: str) -> dict:
        """构造提交请求，供 dry-run 展示。返回 {"url","method","body","flag_key"}。"""
        raise NotImplementedError

    def submit_flag(self, cid: str, flag: str) -> dict:
        """真实提交，返回 {"http_status","payload","accepted","message"}。"""
        raise NotImplementedError

    def is_solved(self, cid: str) -> bool:
        return bool(self.challenge_detail(cid).get("is_solved"))

    def detail_url(self, cid: str) -> str:
        return str(self.platform.get("base_url", "")).rstrip("/")

    # ---- optional ----
    def download_session(self) -> requests.Session:
        s = requests.Session()
        s.headers.update(
            {
                "accept": "*/*",
                "user-agent": self.platform.get(
                    "user_agent",
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/156.0.0.0 Safari/537.36",
                ),
                "connection": "close",
            }
        )
        return s

    def download_file(self, file_info: dict, dest: Path, force: bool = False) -> dict:
        """可选：平台只给 MCP/resource 时，由 adapter 直接把文件写到 dest。

        返回 {"status": "downloaded|skipped|rate_limited|http_error|error", ...}。
        默认抛 NotImplementedError，ingest.py 会回退到 download_session + HTTP。
        """
        raise NotImplementedError(f"{self.name} 不支持 adapter.download_file")

    def ensure_target(self, cid: str, state: dict) -> dict:
        raise NotImplementedError(f"{self.name} 不支持靶机")

    def target_quota(self, state: dict) -> dict:
        return {"active": 0, "limit": 0, "reserve": 0, "free": None, "source": "unsupported", "error": None}

    def cleanup_targets(self, state: dict) -> int:
        return 0
