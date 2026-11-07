"""公共库：配置、鉴权、API、状态读写、锁。"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import requests
import yaml

from adapter_base import HttpError, RateLimitError, backoff_delay, parse_retry_after, request_with_retry

ROOT = Path(__file__).resolve().parents[1]
_cfg_env = os.environ.get("CTF_CONFIG")
CONFIG_PATH = (
    (Path(_cfg_env) if Path(_cfg_env).is_absolute() else ROOT / _cfg_env)
    if _cfg_env
    else None
)
WORKSPACE = ROOT
STATE_DIR = ROOT / "state"
RAW_DIR = ROOT / "raw"
PROBLEMS_DIR = ROOT / "problems"
SECRETS_DIR = ROOT / "secrets"


def setup_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


def now_local() -> datetime:
    return datetime.now().astimezone()


def iso(dt: datetime | None = None) -> str:
    return (dt or now_local()).isoformat(timespec="seconds")


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except Exception:
        return None


def apply_workspace(cfg: dict[str, Any]) -> None:
    """按 config 的 workspace 切换 state/raw/problems/secrets 根目录。"""
    global WORKSPACE, STATE_DIR, RAW_DIR, PROBLEMS_DIR, SECRETS_DIR
    ws = str(cfg.get("workspace") or ".")
    p = Path(ws)
    WORKSPACE = p if p.is_absolute() else ROOT / p
    STATE_DIR = WORKSPACE / "state"
    RAW_DIR = WORKSPACE / "raw"
    PROBLEMS_DIR = WORKSPACE / "problems"
    SECRETS_DIR = WORKSPACE / "secrets"


def resolve_path(rel: str | Path) -> Path:
    """优先 workspace 相对路径，其次项目根相对路径（兼容旧配置）。"""
    p = Path(rel)
    if p.is_absolute():
        return p
    ws = WORKSPACE / p
    if ws.exists():
        return ws
    root = ROOT / p
    if root.exists():
        return root
    return ws


def load_config() -> dict[str, Any]:
    if CONFIG_PATH is None:
        raise SystemExit(
            "未指定平台 workspace。先运行 scripts/new_workspace.py 创建，"
            "然后设置 CTF_CONFIG=workspaces/<platform>/config.yaml"
        )
    with open(CONFIG_PATH, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    apply_workspace(cfg)
    return cfg


def ensure_dirs() -> None:
    for p in (WORKSPACE, STATE_DIR, RAW_DIR, PROBLEMS_DIR, SECRETS_DIR, WORKSPACE / "logs"):
        p.mkdir(parents=True, exist_ok=True)


def get_adapter(cfg: dict[str, Any]):
    """从当前 workspace 的 adapter.py 动态加载平台实现。"""
    import importlib.util

    ws = str(cfg.get("workspace") or "workspaces/default")
    ws_path = Path(ws) if Path(ws).is_absolute() else ROOT / ws
    raw_path = Path(cfg.get("platform", {}).get("adapter_path") or "adapter.py")
    if raw_path.is_absolute():
        adapter_path = raw_path
    elif (ws_path / raw_path).exists():
        adapter_path = ws_path / raw_path
    else:
        adapter_path = ROOT / raw_path

    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    if str(ws_path) not in sys.path:
        sys.path.insert(0, str(ws_path))

    if not adapter_path.exists():
        raise SystemExit(
            f"缺少平台 adapter: {adapter_path}\n"
            "请在该 workspace 下创建 adapter.py（实现 Adapter 类），或在 config 里设置 platform.adapter_path。"
        )
    module_name = f"ctf_adapter_{ws_path.name}"
    spec = importlib.util.spec_from_file_location(module_name, adapter_path)
    if not spec or not spec.loader:
        raise SystemExit(f"无法加载 adapter: {adapter_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cls = getattr(module, "Adapter", None)
    if cls is None:
        raise SystemExit(f"{adapter_path} 里没有 Adapter 类")
    return cls(cfg)


def load_token(cfg: dict[str, Any]) -> str:
    env = os.environ.get("CTF_TOKEN", "").strip() or os.environ.get("DASCTF_TOKEN", "").strip()
    if env:
        return env
    path = resolve_path(cfg["platform"]["token_file"])
    if not path.exists():
        raise SystemExit(f"缺少 token 文件: {path}")
    token = path.read_text(encoding="utf-8").strip()
    if not token:
        raise SystemExit(f"token 文件为空: {path}")
    return token


def make_session(cfg: dict[str, Any], auth: bool = True, json_body: bool = False) -> requests.Session:
    p = cfg["platform"]
    s = requests.Session()
    s.headers.update(
        {
            "accept": "application/json, text/plain, */*",
            "accept-language": "zh-CN,zh;q=0.9",
            "origin": p["base_url"],
            "referer": p.get("referer") or p["base_url"],
            "user-agent": p.get(
                "user_agent",
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/156.0.0.0 Safari/537.36",
            ),
            "x-skip-global-error-message": "true",
        }
    )
    if json_body:
        s.headers["content-type"] = "application/json"
    if auth:
        s.headers["authorization"] = f"Bearer {load_token(cfg)}"
    return s


class ApiError(RuntimeError):
    pass


def list_challenges(cfg: dict[str, Any], page: int = 1, page_size: int | None = None, **filters: Any) -> dict[str, Any]:
    return get_adapter(cfg).list_challenges(page, page_size, **filters)


def challenge_detail(cfg: dict[str, Any], challenge_id: str) -> dict[str, Any]:
    return get_adapter(cfg).challenge_detail(challenge_id)


def detail_url(cfg: dict[str, Any], challenge_id: str) -> str:
    return get_adapter(cfg).detail_url(challenge_id)


def minimal_item(item: dict[str, Any]) -> dict[str, Any]:
    files = item.get("files") or []
    return {
        "id": item["id"],
        "friendly_id": item.get("friendly_id"),
        "name": item.get("name"),
        "category": item.get("category"),
        "difficulty": item.get("difficulty"),
        "points": item.get("points"),
        "solve_count": item.get("solve_count"),
        "is_solved": bool(item.get("is_solved")),
        "is_visible": bool(item.get("is_visible", True)),
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
        "has_files": bool(files),
        "files_count": len(files),
        "has_container": bool(item.get("has_container")),
    }


def atomic_write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def append_jsonl(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def load_state() -> dict[str, Any]:
    state = load_json(STATE_DIR / "state.json")
    if not state:
        state = {
            "meta": {"created_at": iso(), "updated_at": iso()},
            "challenges": {},
            "agents": {},
            "selection": [],
        }
    state.setdefault("challenges", {})
    state.setdefault("agents", {})
    return state


def save_state(state: dict[str, Any]) -> None:
    state.setdefault("meta", {})
    state["meta"]["updated_at"] = iso()
    atomic_write_json(STATE_DIR / "state.json", state)


def load_catalog() -> dict[str, Any]:
    return load_json(STATE_DIR / "catalog.json", {"fetched_at": None, "total": 0, "items": []})


def save_catalog(catalog: dict[str, Any]) -> None:
    atomic_write_json(STATE_DIR / "catalog.json", catalog)


def load_selection() -> dict[str, Any]:
    return load_json(STATE_DIR / "selection.json", {"challenges": []})


def append_event(event_type: str, **fields: Any) -> None:
    append_jsonl(
        STATE_DIR / "events.jsonl",
        {"ts": iso(), "type": event_type, **fields},
    )


def event_log_tail(n: int = 20) -> list[dict[str, Any]]:
    path = STATE_DIR / "events.jsonl"
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()[-n:]
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


@contextlib.contextmanager
def state_lock(name: str = "state", stale_minutes: int = 20):
    """防止两个调度循环同时改状态。"""
    ensure_dirs()
    lock_path = STATE_DIR / f".{name}.lock"
    if lock_path.exists():
        age = (time.time() - lock_path.stat().st_mtime) / 60
        if age < stale_minutes:
            raise SystemExit(f"状态锁被占用（{age:.1f} 分钟）: {lock_path}")
        lock_path.unlink(missing_ok=True)
    lock_path.write_text(json.dumps({"pid": os.getpid(), "ts": iso()}), encoding="utf-8")
    try:
        yield
    finally:
        lock_path.unlink(missing_ok=True)


def md5_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        while True:
            block = f.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def safe_name(name: str, fallback: str = "file") -> str:
    name = Path(str(name or fallback)).name
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    name = name[:120]
    if not name:
        name = fallback
    stem = name.split(".")[0].upper()
    if stem in {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }:
        name = f"_{name}"
    return name


def find_challenge(state: dict[str, Any], key: str) -> tuple[str, dict[str, Any]]:
    """按 friendly_id / uuid / 目录名 / 名称查找题目。"""
    key = key.strip()
    if key in state["challenges"]:
        return key, state["challenges"][key]
    lowered = key.lower()
    for cid, ch in state["challenges"].items():
        if (
            (ch.get("friendly_id") or "").lower() == lowered
            or (ch.get("dir") or "").lower() == lowered
            or Path(ch.get("dir") or "").name.lower() == lowered
            or (ch.get("name") or "").lower() == lowered
        ):
            return cid, ch
    # 模糊匹配
    matches = [
        (cid, ch)
        for cid, ch in state["challenges"].items()
        if lowered in (ch.get("name") or "").lower() or lowered in (ch.get("friendly_id") or "").lower()
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise SystemExit(f"题目关键字有歧义: {key} -> {[m[1].get('friendly_id') for m in matches]}")
    raise SystemExit(f"找不到题目: {key}")


def budget_for(cfg: dict[str, Any], category: str) -> int:
    budgets = cfg["limits"].get("budget_minutes", {})
    return int(budgets.get(category, budgets.get("MISC", 45)))


def dir_for_challenge(ch: dict[str, Any]) -> Path:
    rel = ch.get("dir") or f"problems/{ch.get('friendly_id') or ch['id']}"
    return ROOT / rel


def human_age(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    seconds = max(0, seconds)
    if seconds < 60:
        return f"{seconds:.0f}s"
    if seconds < 3600:
        return f"{seconds/60:.0f}m"
    return f"{seconds/3600:.1f}h"


def deadline_after(minutes: int) -> datetime:
    return now_local() + timedelta(minutes=minutes)
