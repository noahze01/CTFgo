#!/usr/bin/env python3
"""生成一轮调度计划（只读，不改状态）。主 agent 每轮醒来先跑它。

用法:
  python scripts/cycle.py
  python scripts/cycle.py --json
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402
import monitor  # noqa: E402


def created_recently(item: dict, minutes: int = 120) -> bool:
    dt = C.parse_dt(item.get("created_at"))
    if not dt:
        return False
    return C.now_local() - dt <= timedelta(minutes=minutes)


def bucket_of_solve_count(sc: int) -> str:
    if sc >= 100:
        return "high"
    if sc >= 20:
        return "mid"
    if sc >= 3:
        return "low"
    return "verylow"


def order_portfolio(
    queue: list[dict],
    running: list[dict],
    catalog: dict[str, dict],
    target: dict[str, float],
) -> list[dict]:
    """按 50/30/20 桶配额重排队列；桶内用 priority 排序。"""
    counts = {b: 0 for b in ("high", "mid", "low", "verylow")}
    for r in running:
        item = catalog.get(r.get("challenge_id") or "") or {}
        b = bucket_of_solve_count(int(item.get("solve_count") or 0))
        counts[b] += 1
    total = max(1, len(queue) + len(running))
    ordered: list[dict] = []
    pool = list(queue)
    while pool:
        def deficit(j: dict) -> float:
            b = j.get("bucket", "mid")
            return float(target.get(b, 0.0)) - counts.get(b, 0) / total

        best = max(pool, key=lambda j: (deficit(j), j.get("priority", 0)))
        ordered.append(best)
        pool.remove(best)
        counts[best.get("bucket", "mid")] += 1
    return ordered


def priority_score(cfg: dict, ch: dict, item: dict | None, mode: str | None = None) -> float:
    mode = mode or cfg["priority"].get("mode", "practice")
    if mode == "competition":
        fresh = 1000 if item and created_recently(item) else 0
        return fresh - int((item or {}).get("solve_count") or ch.get("solve_count") or 0)
    return int((item or {}).get("solve_count") or ch.get("solve_count") or 0)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--mode", choices=["practice", "competition", "portfolio", "hybrid"], default=None)
    args = parser.parse_args()

    C.setup_console()
    cfg = C.load_config()
    state = C.load_state()
    mode = args.mode or cfg["priority"].get("mode", "practice")
    target_quota = C.get_adapter(cfg).target_quota(state)
    target_free = target_quota.get("free")
    if target_quota.get("error"):
        # 配额查询失败/限流：本轮容器题全部 deferred，非容器题继续
        target_free = 0
    catalog = {x["id"]: x for x in C.load_catalog().get("items", [])}
    rows = monitor.scan_attempts(cfg, state)
    now = C.now_local()

    max_solvers = int(cfg["limits"]["max_solvers"])
    reserve = int(cfg["limits"].get("reserve_slots", 0))
    running = [r for r in rows if r["attempt_status"] == "running"]
    used_slots = {r["slot"] for r in running if r["slot"]}
    free_count = max(0, max_solvers - len(running))
    free_slots = [i for i in range(1, max_solvers + 1) if i not in used_slots][:free_count]
    usable = max(0, len(free_slots) - reserve)

    max_attempts = int(cfg["limits"]["max_attempts_per_challenge"])
    queue = []
    new_challenges = []
    for cid, ch in state["challenges"].items():
        st = ch.get("state")
        attempts = ch.get("attempts") or []
        if st == "NEW":
            new_challenges.append({"id": cid, "friendly_id": ch.get("friendly_id"), "name": ch.get("name")})
            continue
        if st in ("SOLVED", "FROZEN", "RUNNING", "VERIFYING"):
            continue
        if st == "COLD":
            until = C.parse_dt(ch.get("cold_until"))
            if until and until > now:
                continue
        if len(attempts) >= max_attempts:
            continue
        item = catalog.get(cid) or {}
        sc = int(item.get("solve_count") or ch.get("solve_count") or 0)
        queue.append(
            {
                "id": cid,
                "friendly_id": ch.get("friendly_id"),
                "name": ch.get("name"),
                "category": ch.get("category"),
                "difficulty": ch.get("difficulty"),
                "state": st,
                "attempts": len(attempts),
                "solve_count": sc,
                "bucket": bucket_of_solve_count(sc),
                "has_container": bool(ch.get("has_container")),
                "priority": priority_score(cfg, ch, catalog.get(cid), mode),
            }
        )
    if mode == "portfolio":
        target = cfg["priority"].get("portfolio") or {"high": 0.5, "mid": 0.3, "low": 0.2, "verylow": 0.0}
        queue = order_portfolio(queue, running, catalog, target)
    elif mode == "hybrid":
        # 先吃完 high 桶（高解出/简单题），再按 portfolio 配额吃中低档
        target = cfg["priority"].get("portfolio") or {"high": 0.5, "mid": 0.3, "low": 0.2, "verylow": 0.0}
        high = [j for j in queue if j.get("bucket") == "high"]
        rest = [j for j in queue if j.get("bucket") != "high"]
        high.sort(key=lambda x: (-x["priority"], x["friendly_id"] or ""))
        queue = high + order_portfolio(rest, running, catalog, target)
    else:
        queue.sort(key=lambda x: (-x["priority"], x["friendly_id"] or ""))

    stalled = [r for r in rows if r["attempt_status"] == "running" and r["status"] in ("stalled", "no_progress", "no_heartbeat", "handoff")]
    candidates = [r for r in rows if r["attempt_status"] == "running" and r["status"] == "candidate"]
    verifying = []
    for cid, ch in state["challenges"].items():
        if ch.get("state") != "VERIFYING":
            continue
        base = C.dir_for_challenge(ch)
        flags = sorted((base / "attempts").glob("a*/candidate_flag.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
        if flags:
            verifying.append(
                {
                    "challenge": ch.get("friendly_id"),
                    "flag_path": str(flags[0].relative_to(C.ROOT)),
                    "dir": str(flags[0].parent.relative_to(C.ROOT)),
                }
            )
    overdue = [
        r
        for r in rows
        if r["attempt_status"] == "running"
        and r["elapsed_min"] is not None
        and r["budget_min"]
        and r["elapsed_min"] > r["budget_min"]
        and r not in stalled
        and r["status"] != "candidate"
    ]

    renew_before = int(cfg.get("targets", {}).get("renew_before_minutes", 10))
    target_actions = []
    for cid, ch in state["challenges"].items():
        if not ch.get("has_container"):
            continue
        target = ch.get("target") or {}
        status = target.get("status")
        dt = C.parse_dt(target.get("expires_at"))
        if ch.get("state") in ("SOLVED", "FROZEN") and target and status != "deleted":
            target_actions.append({"action": "cleanup-target", "challenge": ch.get("friendly_id"), "status": status})
            continue
        if status == "running" and dt and dt - now <= timedelta(minutes=renew_before):
            target_actions.append({"action": "renew-target", "challenge": ch.get("friendly_id"), "expires_at": target.get("expires_at")})
        elif any(r["challenge_id"] == cid for r in running) and status != "running":
            target_actions.append({"action": "ensure-target", "challenge": ch.get("friendly_id"), "status": status or "none"})

    solver_submit = bool(cfg["submission"].get("solver_submit", False))
    solver_requires_verifier = bool(cfg["submission"].get("solver_requires_verifier", False))
    candidate_needs_verify = (not solver_submit) or solver_requires_verifier

    actions = []
    for c in new_challenges:
        actions.append({"action": "ingest", "challenge": c["friendly_id"], "id": c["id"]})
    for r in candidates:
        if not candidate_needs_verify:
            # 默认 solver 自己提交；不额外派 Verifier，避免重复提交
            continue
        actions.append(
            {
                "action": "verify",
                "challenge": r["friendly_id"],
                "attempt": r["attempt"],
                "flag_path": f"{r['dir']}/candidate_flag.txt",
            }
        )
    for v in verifying:
        actions.append({"action": "verify", "challenge": v["challenge"], "flag_path": v["flag_path"]})
    for r in stalled + overdue:
        idx = r["elapsed_min"] is not None and r["budget_min"] and r["elapsed_min"] > r["budget_min"]
        actions.append(
            {
                "action": "replace",
                "challenge": r["friendly_id"],
                "attempt": r["attempt"],
                "reason": r["status"] if not idx else "overdue",
                "next_attempt": r["attempt"] + 1,
                "note": (r["heartbeat"] or {}).get("last_action", "") if r["heartbeat"] else "",
            }
        )
    actions.extend(target_actions)

    slots = iter(free_slots)
    deferred_target = []
    dispatched = 0
    for item in queue:
        if dispatched >= usable:
            break
        if item.get("has_container"):
            if target_free is not None and target_free <= 0:
                deferred_target.append(
                    {
                        "challenge": item["friendly_id"],
                        "reason": "target_quota_full",
                        "target_quota": target_quota,
                    }
                )
                continue
            if target_free is not None:
                target_free -= 1
        slot = next(slots, None)
        if slot is None:
            break
        actions.append(
            {
                "action": "dispatch",
                "challenge": item["friendly_id"],
                "id": item["id"],
                "slot": slot,
                "category": item["category"],
                "budget_min": C.budget_for(cfg, item["category"] or "MISC"),
                "attempts": item["attempts"],
                "strategy_hint": "首次尝试：从 description.md 和附件指纹开始"
                if item["attempts"] == 0
                else "换思路重试：先读上一次 HANDOFF，禁止重复已排除的路线",
            }
        )
        dispatched += 1

    if not queue:
        utility_pool = []
        for r in rows:
            if r["challenge_state"] == "VERIFYING" and r["has_candidate_flag"]:
                utility_pool.append(
                    {
                        "task": "verify-flag",
                        "challenge": r["friendly_id"],
                        "output": f"{r['dir']}/verify.md",
                        "detail": "独立复现候选 flag，禁止先读 solution.md",
                    }
                )
        solved = [(cid, ch) for cid, ch in state["challenges"].items() if ch.get("state") == "SOLVED"]
        for cid, ch in solved[:2]:
            utility_pool.append(
                {
                    "task": "writeup",
                    "challenge": ch.get("friendly_id"),
                    "output": f"{ch.get('dir')}/writeup.md",
                    "detail": "整理标准 writeup：思路、脚本、复现步骤、坑点",
                }
            )
        categories = Counter((ch.get("category") or "MISC") for ch in state["challenges"].values())
        for cat, _ in categories.most_common():
            utility_pool.append(
                {
                    "task": "toolchain-check",
                    "category": cat,
                    "output": f"state/utility/{cat.lower()}-toolchain.md",
                    "detail": f"检查 {cat} 类常用工具是否可用，记录版本与缺失项",
                }
            )
        existing = {
            a.get("task")
            for a in actions
        }
        added = 0
        for task in utility_pool:
            if added >= usable:
                break
            key = f"{task['task']}:{task.get('challenge') or task.get('category')}"
            if key in existing:
                continue
            actions.append({"action": "utility", **task})
            existing.add(key)
            added += 1

    plan = {
        "generated_at": C.iso(),
        "mode": mode,
        "slots": {"max": max_solvers, "running": len(running), "free": len(free_slots), "usable": usable, "reserved": reserve},
        "queue": queue,
        "new_challenges": new_challenges,
        "stalled": stalled,
        "overdue": overdue,
        "candidates": candidates,
        "candidate_policy": "solver_submit" if not candidate_needs_verify else "verifier",
        "verifying": verifying,
        "target_actions": target_actions,
        "target_quota": target_quota,
        "deferred_target": deferred_target,
        "actions": actions,
    }

    if args.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0

    print(f"=== 调度计划 {plan['generated_at']} (mode={plan['mode']}) ===")
    print(f"槽位: max={max_solvers} running={len(running)} free={len(free_slots)} usable={usable} (预留 {reserve})")
    if target_quota.get("limit") or target_quota.get("free") is not None:
        print(
            f"容器槽: active={target_quota.get('active')} limit={target_quota.get('limit')} "
            f"reserve={target_quota.get('reserve')} free={target_quota.get('free')} "
            f"source={target_quota.get('source')}"
        )
    if target_quota.get("error"):
        print(f"容器配额查询失败: {target_quota['error']}（本轮容器题全部 deferred）")
    if deferred_target:
        print("容器配额不足，暂缓: " + ", ".join(x["challenge"] for x in deferred_target))
    if new_challenges:
        print(f"待入库: {len(new_challenges)} 道")
    if queue:
        print("队列:")
        for q in queue[:10]:
            print(
                f"  - {q['friendly_id']} [{q['category']}/{q['difficulty']}] "
                f"attempts={q['attempts']} solves={q['solve_count']} state={q['state']}"
            )
    if stalled:
        print("停滞:")
        for r in stalled:
            print(f"  - {r['friendly_id']} a{r['attempt']} status={r['status']} hb_age={r['heartbeat_age_min']}m")
    if overdue:
        print("超时:")
        for r in overdue:
            print(f"  - {r['friendly_id']} a{r['attempt']} elapsed={r['elapsed_min']}m budget={r['budget_min']}m")
    if candidates:
        print("候选 flag:")
        for r in candidates:
            print(f"  - {r['friendly_id']} a{r['attempt']} -> {r['dir']}/candidate_flag.txt")
    print("动作:")
    if not actions:
        print("  （无；可等待或检查是否漏选题目）")
    for a in actions:
        extra = " ".join(f"{k}={v}" for k, v in a.items() if k not in ("action", "challenge", "id"))
        print(f"  - {a['action']:<8} {a.get('challenge') or a.get('category') or ''} {extra}".rstrip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
