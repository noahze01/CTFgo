#!/usr/bin/env python3
"""巡检所有解题尝试：心跳年龄、产物变化、候选 flag、HANDOFF。

用法:
  python scripts/monitor.py
  python scripts/monitor.py --json
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402


def latest_mtime(directory: Path) -> float | None:
    if not directory.exists():
        return None
    latest = None
    try:
        for p in directory.rglob("*"):
            if p.is_file():
                m = p.stat().st_mtime
                latest = m if latest is None else max(latest, m)
    except OSError:
        pass
    return latest


def heartbeat_time(path: Path, hb: dict | None) -> tuple[datetime | None, str]:
    if hb and hb.get("ts"):
        dt = C.parse_dt(str(hb["ts"]))
        if dt:
            return dt, "heartbeat"
    if path.exists():
        return datetime.fromtimestamp(path.stat().st_mtime).astimezone(), "mtime"
    return None, "none"


def scan_attempts(cfg: dict, state: dict) -> list[dict]:
    now = C.now_local()
    stall_hb = float(cfg["limits"]["stall_heartbeat_minutes"])
    stall_np = float(cfg["limits"]["stall_no_progress_minutes"])
    rows = []
    for cid, ch in state.get("challenges", {}).items():
        base = C.dir_for_challenge(ch)
        for att in ch.get("attempts") or []:
            n = att.get("n")
            adir = base / "attempts" / f"a{n}"
            hb_path = adir / "heartbeat.json"
            hb = C.load_json(hb_path)
            hb_dt, hb_src = heartbeat_time(hb_path, hb)
            age_min = None if hb_dt is None else (now - hb_dt).total_seconds() / 60

            started = C.parse_dt(att.get("started_at"))
            elapsed_min = None if started is None else (now - started).total_seconds() / 60

            mtimes = [
                m
                for m in (
                    latest_mtime(adir / "work"),
                    (adir / "notes.md").stat().st_mtime if (adir / "notes.md").exists() else None,
                    (adir / "solution.md").stat().st_mtime if (adir / "solution.md").exists() else None,
                    (adir / "HANDOFF.md").stat().st_mtime if (adir / "HANDOFF.md").exists() else None,
                )
                if m is not None
            ]
            progress_age = None if not mtimes else (now.timestamp() - max(mtimes)) / 60

            has_flag = (adir / "candidate_flag.txt").exists()
            has_handoff = (adir / "HANDOFF.md").exists()
            closed = att.get("status") and att.get("status") != "running"

            if closed:
                status = att.get("status")
            elif has_flag:
                status = "candidate"
            elif has_handoff:
                status = "handoff"
            elif hb_dt is None:
                if progress_age is not None and progress_age <= stall_np:
                    status = "active"  # 有产物但没写心跳，不误杀
                elif elapsed_min is not None and elapsed_min < stall_hb:
                    status = "starting"
                else:
                    status = "no_heartbeat"
            elif age_min is not None and age_min > stall_hb:
                if progress_age is not None and progress_age <= stall_np:
                    status = "active_stale_hb"
                else:
                    status = "stalled"
            elif progress_age is not None and progress_age > stall_np:
                status = "no_progress"
            else:
                status = "healthy"

            rows.append(
                {
                    "challenge_id": cid,
                    "friendly_id": ch.get("friendly_id"),
                    "name": ch.get("name"),
                    "category": ch.get("category"),
                    "challenge_state": ch.get("state"),
                    "attempt": n,
                    "strategy": att.get("strategy"),
                    "slot": att.get("slot"),
                    "attempt_status": att.get("status"),
                    "status": status,
                    "heartbeat_age_min": None if age_min is None else round(age_min, 1),
                    "progress_age_min": None if progress_age is None else round(progress_age, 1),
                    "elapsed_min": None if elapsed_min is None else round(elapsed_min, 1),
                    "budget_min": att.get("budget_min"),
                    "has_candidate_flag": has_flag,
                    "has_handoff": has_handoff,
                    "heartbeat_src": hb_src,
                    "heartbeat": hb,
                    "dir": str(adir.relative_to(C.ROOT)),
                }
            )
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    C.setup_console()
    cfg = C.load_config()
    state = C.load_state()
    rows = scan_attempts(cfg, state)
    report = {"generated_at": C.iso(), "attempts": rows}
    C.atomic_write_json(C.STATE_DIR / "monitor.json", report)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if not rows:
        print("当前没有运行中的 attempt。")
        return 0

    print(f"{'题目':<18} {'a':>2} {'状态':<12} {'心跳':>5} {'无进展':>6} {'用时':>5}  备注")
    for r in rows:
        note = []
        if r["has_candidate_flag"]:
            note.append("候选flag")
        if r["has_handoff"]:
            note.append("HANDOFF")
        if r["heartbeat"] and r["heartbeat"].get("last_action"):
            note.append(str(r["heartbeat"]["last_action"])[:40])
        print(
            f"{str(r['friendly_id']):<18} {r['attempt']:>2} {str(r['status']):<12} "
            f"{C.human_age(r['heartbeat_age_min']*60 if r['heartbeat_age_min'] is not None else None):>5} "
            f"{C.human_age(r['progress_age_min']*60 if r['progress_age_min'] is not None else None):>6} "
            f"{C.human_age(r['elapsed_min']*60 if r['elapsed_min'] is not None else None):>5}  {' / '.join(note)}"
        )
    print(f"\n巡检结果: {C.STATE_DIR / 'monitor.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
