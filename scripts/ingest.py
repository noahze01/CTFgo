#!/usr/bin/env python3
"""下载题目详情与附件，安全解压，落盘为 problem.json / description.md。

用法:
  python scripts/ingest.py                 # 入库当前 selection
  python scripts/ingest.py --all-new       # 入库所有 NEW 状态题目
  python scripts/ingest.py --challenge PCHAL-2026-0005
  python scripts/ingest.py --force         # 重新下载/解压
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tarfile
import time
import zipfile
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402


def safe_target(base: Path, member: str) -> Path:
    member = member.replace("\\", "/").lstrip("/")
    if not member or member.startswith("../") or "/../" in member or ":" in member:
        raise ValueError(f"非法归档路径: {member!r}")
    target = (base / member).resolve()
    if not target.is_relative_to(base.resolve()):
        raise ValueError(f"归档路径越界: {member!r}")
    return target


def extract_zip(path: Path, dest: Path, cfg: dict) -> dict:
    max_bytes = int(cfg["ingest"]["max_extract_mb"]) * 1024 * 1024
    max_entries = int(cfg["ingest"]["max_extract_entries"])
    info = {"type": "zip", "dest": str(dest), "entries": 0, "skipped": [], "encrypted": False}
    with zipfile.ZipFile(path) as zf:
        members = zf.infolist()
        if len(members) > max_entries:
            return {**info, "error": f"条目数 {len(members)} 超过上限 {max_entries}"}
        if sum(m.file_size for m in members) > max_bytes:
            return {**info, "error": "解压后大小超过上限"}
        for member in members:
            if member.flag_bits & 0x1:
                info["encrypted"] = True
                info["skipped"].append(f"{member.filename} (加密)")
                continue
            if member.is_dir():
                continue
            mode = (member.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                info["skipped"].append(f"{member.filename} (symlink)")
                continue
            try:
                target = safe_target(dest, member.filename)
            except ValueError as exc:
                info["skipped"].append(str(exc))
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, 1 << 20)
            info["entries"] += 1
    return info


def extract_tar(path: Path, dest: Path, cfg: dict) -> dict:
    max_bytes = int(cfg["ingest"]["max_extract_mb"]) * 1024 * 1024
    max_entries = int(cfg["ingest"]["max_extract_entries"])
    info = {"type": "tar", "dest": str(dest), "entries": 0, "skipped": []}
    with tarfile.open(path, "r:*") as tf:
        members = tf.getmembers()
        if len(members) > max_entries:
            return {**info, "error": f"条目数 {len(members)} 超过上限 {max_entries}"}
        if sum(m.size for m in members) > max_bytes:
            return {**info, "error": "解压后大小超过上限"}
        for member in members:
            if not member.isfile():
                if member.isdir():
                    continue
                info["skipped"].append(f"{member.name} (非普通文件)")
                continue
            try:
                target = safe_target(dest, member.name)
            except ValueError as exc:
                info["skipped"].append(str(exc))
                continue
            src = tf.extractfile(member)
            if src is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, 1 << 20)
            info["entries"] += 1
    return info


def maybe_extract(path: Path, files_dir: Path, cfg: dict, force: bool) -> dict | None:
    if not cfg["ingest"].get("extract_archives", True):
        return None
    extract_root = files_dir / "extracted"
    dest = extract_root / path.stem
    if dest.exists() and not force:
        return {"type": "skipped-existing", "dest": str(dest)}
    if dest.exists() and force:
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    try:
        if zipfile.is_zipfile(path):
            return extract_zip(path, dest, cfg)
        if tarfile.is_tarfile(path):
            return extract_tar(path, dest, cfg)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}", "dest": str(dest)}
    return None


def download_file(sess, cfg: dict, url: str, target: Path, expected_md5: str | None, force: bool) -> dict:
    max_bytes = int(cfg["ingest"]["max_file_mb"]) * 1024 * 1024
    if target.exists() and not force:
        actual = C.md5_file(target)
        if not expected_md5 or actual == expected_md5:
            return {"status": "skipped", "size": target.stat().st_size, "md5": actual}
    part = target.with_suffix(target.suffix + ".part")
    http_cfg = cfg.get("http") or {}
    max_retries = max(1, int(http_cfg.get("max_retries", 4)))
    base_delay = float(http_cfg.get("base_delay_seconds", 1.0))
    max_delay = float(http_cfg.get("max_delay_seconds", 30.0))
    retry_statuses = {429, 500, 502, 503, 504}

    for attempt in range(max_retries):
        try:
            with sess.get(url, stream=True, timeout=120) as resp:
                if resp.status_code in retry_statuses:
                    retry_after = C.parse_retry_after(resp.headers.get("Retry-After"))
                    if attempt + 1 >= max_retries:
                        return {
                            "status": "rate_limited" if resp.status_code == 429 else "http_error",
                            "http_status": resp.status_code,
                            "retry_after": retry_after,
                        }
                    time.sleep(C.backoff_delay(attempt, base_delay, max_delay, retry_after))
                    continue
                if 400 <= resp.status_code < 500:
                    return {"status": "error", "http_status": resp.status_code}
                resp.raise_for_status()
                declared = int(resp.headers.get("content-length") or 0)
                if declared > max_bytes:
                    return {"status": "skipped-too-large", "declared": declared}
                written = 0
                with open(part, "wb") as f:
                    for block in resp.iter_content(1 << 20):
                        if not block:
                            continue
                        written += len(block)
                        if written > max_bytes:
                            raise ValueError(f"文件超过 {cfg['ingest']['max_file_mb']}MB 上限")
                        f.write(block)
            part.replace(target)
            actual = C.md5_file(target)
            ok = (not expected_md5) or actual == expected_md5
            return {
                "status": "downloaded" if ok else "md5-mismatch",
                "size": target.stat().st_size,
                "md5": actual,
                "expected_md5": expected_md5,
            }
        except ValueError as exc:
            part.unlink(missing_ok=True)
            return {"status": "skipped-too-large", "error": str(exc)}
        except requests.RequestException as exc:
            part.unlink(missing_ok=True)
            if attempt + 1 >= max_retries:
                return {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
            time.sleep(C.backoff_delay(attempt, base_delay, max_delay))
        except Exception as exc:  # noqa: BLE001
            part.unlink(missing_ok=True)
            if attempt + 1 >= max_retries:
                return {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
            time.sleep(C.backoff_delay(attempt, base_delay, max_delay))
    return {"status": "error"}


def build_description(detail: dict) -> str:
    lines = [
        f"# {detail.get('name')}",
        "",
        f"- 平台 ID: `{detail.get('friendly_id')}`",
        f"- UUID: `{detail.get('id')}`",
        f"- 分类: {detail.get('category')} / {detail.get('difficulty')}",
        f"- 分值: {detail.get('points')}（解出 {detail.get('solve_count')} 人）",
        f"- flag 模式: {detail.get('flag_completion_mode')}；多次提交: {detail.get('allows_multiple_flag_submissions')}",
        "",
        "## 题目描述",
        "",
        (detail.get("description") or "（无描述）").strip(),
        "",
        "## 附件",
        "",
    ]
    files = detail.get("files") or []
    if files:
        lines += ["| # | 文件名 | 大小 | MD5 |", "|---|---|---|---|"]
        for i, f in enumerate(files, 1):
            lines.append(f"| {i} | {f.get('file_name')} | {f.get('file_size')} | {f.get('file_md5')} |")
    else:
        lines.append("（无附件）")
    lines += [
        "",
        "## 本地目录",
        "",
        "- 原始附件: `files/`",
        "- 解压结果: `files/extracted/<附件名>/`（若能自动解压）",
        "- 解题尝试: `attempts/a1/` ...",
        "",
    ]
    return "\n".join(lines)


def ingest_one(cfg: dict, state: dict, key: str, force: bool) -> dict:
    cid, ch = C.find_challenge(state, key)
    if ch.get("state") == "SOLVED" and not force:
        return {"challenge": key, "status": "skipped-solved"}

    detail = C.challenge_detail(cfg, cid)
    fid = detail.get("friendly_id") or cid
    base = C.PROBLEMS_DIR / str(fid)
    files_dir = base / "files"
    attempts_dir = base / "attempts"
    files_dir.mkdir(parents=True, exist_ok=True)
    attempts_dir.mkdir(parents=True, exist_ok=True)

    C.atomic_write_json(
        base / "problem.json",
        {
            "detail": detail,
            "local": {
                "challenge_id": cid,
                "dir": str(base.relative_to(C.ROOT)),
                "ingested_at": C.iso(),
                "source": C.detail_url(cfg, cid),
            },
        },
    )
    (base / "description.md").write_text(build_description(detail), encoding="utf-8", newline="\n")

    # 附件下载：优先 adapter.download_file（MCP-only 平台），否则回退到 HTTP 会话。
    adapter = C.get_adapter(cfg)
    plain = None
    results = []
    for idx, f in enumerate(detail.get("files") or [], 1):
        url = f.get("download_url") or f.get("file_url")
        name = f"{idx:02d}-{C.safe_name(f.get('file_name') or f.get('file_id') or f'file{idx}')}"
        target = files_dir / name
        res = None
        file_dl = getattr(adapter, "download_file", None)
        if callable(file_dl):
            try:
                res = file_dl(f, target, force)
            except NotImplementedError:
                res = None
        if res is None:
            if not url:
                continue
            if plain is None:
                plain = adapter.download_session()
                plain.headers["accept"] = "*/*"
            res = download_file(plain, cfg, url, target, f.get("file_md5"), force)
        res.update(
            {
                "name": name,
                "url": url or f.get("file_id") or f"mcp:{f.get('id') or f.get('file_name') or idx}",
                "declared_size": f.get("file_size"),
            }
        )
        if res.get("status") in ("downloaded", "skipped", "md5-mismatch"):
            ext = maybe_extract(target, files_dir, cfg, force)
            if ext:
                res["extract"] = ext
        results.append(res)

    # 状态更新
    now = C.iso()
    ch.update(
        {
            "state": "INGESTED",
            "dir": str(base.relative_to(C.ROOT)),
            "ingested_at": now,
            "updated_at": now,
            "has_container": bool(detail.get("has_container")),
            "file_count": len(detail.get("files") or []),
            "files": [
                {
                    "name": r["name"],
                    "status": r["status"],
                    "size": r.get("size"),
                    "md5": r.get("md5"),
                }
                for r in results
            ],
        }
    )
    if ch.get("attempts") is None:
        ch["attempts"] = []
    C.append_event("challenge.ingested", id=cid, friendly_id=fid, files=len(results), dir=ch["dir"])
    return {
        "challenge": fid,
        "name": detail.get("name"),
        "status": "ok",
        "dir": ch["dir"],
        "files": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--challenge", help="friendly_id 或 uuid")
    parser.add_argument("--all-new", action="store_true", help="入库所有 NEW/INGESTED 题目")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    C.setup_console()
    cfg = C.load_config()
    C.ensure_dirs()
    state = C.load_state()

    if args.challenge:
        keys = [args.challenge]
    elif args.all_new:
        keys = [cid for cid, ch in state["challenges"].items() if ch.get("state") in ("NEW", "INGESTED")]
    else:
        keys = C.load_selection().get("challenges") and [
            x["id"] for x in C.load_selection()["challenges"]
        ] or [cid for cid, ch in state["challenges"].items() if ch.get("state") == "NEW"]
    if args.limit:
        keys = keys[: args.limit]
    if not keys:
        raise SystemExit("没有待入库题目：先运行 scripts/select.py --all")

    reports = []
    errors = 0
    rate_limited = False
    http_error = False
    with C.state_lock("state"):
        for key in keys:
            try:
                rep = ingest_one(cfg, state, key, args.force)
                reports.append(rep)
                print(f"[ingest] {rep['challenge']}: {rep['status']}")
                for f in rep.get("files", []):
                    print(f"    - {f['name']}: {f['status']} ({f.get('size')} bytes)")
                    if f.get("extract"):
                        ex = f["extract"]
                        print(f"      extract: {ex.get('type')} entries={ex.get('entries')} {ex.get('error','')}".rstrip())
                file_statuses = {f.get("status") for f in rep.get("files", [])}
                if "rate_limited" in file_statuses:
                    rate_limited = True
                    print("[ingest] 附件下载被限流，本轮停止后续题目", file=sys.stderr)
                    break
                if "http_error" in file_statuses:
                    http_error = True
                    print("[ingest] 附件下载遇到平台 5xx，本轮停止后续题目", file=sys.stderr)
                    break
            except C.RateLimitError as exc:
                errors += 1
                rate_limited = True
                reports.append(
                    {
                        "challenge": key,
                        "status": "rate_limited",
                        "retry_after": exc.retry_after,
                        "error": str(exc),
                    }
                )
                print(f"[ingest] {key}: 429 限流，本轮停止后续题目", file=sys.stderr)
                break
            except C.HttpError as exc:
                errors += 1
                http_error = True
                reports.append(
                    {
                        "challenge": key,
                        "status": "http_error",
                        "status_code": exc.status_code,
                        "error": str(exc),
                    }
                )
                print(f"[ingest] {key}: 平台 HTTP {exc.status_code}，本轮停止", file=sys.stderr)
                break
            except Exception as exc:  # noqa: BLE001
                errors += 1
                reports.append({"challenge": key, "status": "error", "error": f"{type(exc).__name__}: {exc}"})
                print(f"[ingest] {key}: ERROR {type(exc).__name__}: {exc}", file=sys.stderr)
        C.save_state(state)

    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2))
    if rate_limited:
        return 3
    if http_error:
        return 4
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
