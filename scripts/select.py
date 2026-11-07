#!/usr/bin/env python3
"""从目录中选题（默认按分类均衡），并初始化 state.json。

默认选择当前 catalog 中所有可见且未解题目（count: 0 = 全部）。
用法:
  python scripts/select.py --all
  python scripts/select.py --count 10
  python scripts/select.py --count 10 --difficulty Easy --category MISC,WEB --seed 42
  python scripts/select.py --ids PCHAL-2026-0005,PCHAL-2026-0006
"""
from __future__ import annotations

import argparse
import random
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402


def split_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [x.strip() for x in value.split(",") if x.strip()]


def bucket_of(item: dict) -> str:
    sc = int(item.get("solve_count") or 0)
    if sc >= 100:
        return "high"
    if sc >= 20:
        return "mid"
    if sc >= 3:
        return "low"
    return "verylow"


def pick_portfolio(
    items: list[dict],
    count: int,
    quotas: dict,
    rng: random.Random,
) -> list[dict]:
    """按高/中/低/极低配额选题，桶内按类别轮转，尽量覆盖多类别。"""
    pools: dict[str, list[dict]] = defaultdict(list)
    for item in items:
        pools[bucket_of(item)].append(item)
    for pool in pools.values():
        rng.shuffle(pool)

    order = ["high", "mid", "low", "verylow"]
    total_q = sum(max(0, int(quotas.get(b, 0))) for b in order) or count
    alloc: dict[str, int] = {}
    for b in order:
        alloc[b] = int(round(count * max(0, int(quotas.get(b, 0))) / total_q))
    # 修正四舍五入导致的差额
    while sum(alloc.values()) < count:
        for b in order:
            if sum(alloc.values()) >= count:
                break
            alloc[b] += 1
    while sum(alloc.values()) > count:
        for b in reversed(order):
            if sum(alloc.values()) <= count:
                break
            if alloc[b] > 0:
                alloc[b] -= 1

    chosen: list[dict] = []
    chosen_ids: set[str] = set()
    for b in order:
        need = alloc.get(b, 0)
        if need <= 0:
            continue
        by_cat: dict[str, list[dict]] = defaultdict(list)
        for x in pools.get(b, []):
            by_cat[x.get("category") or "UNKNOWN"].append(x)
        cats = sorted(by_cat)
        rng.shuffle(cats)
        idx = 0
        while need > 0 and any(by_cat[c] for c in cats):
            cat = cats[idx % len(cats)]
            idx += 1
            if by_cat[cat]:
                x = by_cat[cat].pop()
                if x["id"] not in chosen_ids:
                    chosen.append(x)
                    chosen_ids.add(x["id"])
                    need -= 1

    # 配额不足时用剩余题按 solve_count 从高到低补齐
    leftovers = sorted(
        (x for x in items if x["id"] not in chosen_ids),
        key=lambda x: int(x.get("solve_count") or 0),
        reverse=True,
    )
    for x in leftovers:
        if len(chosen) >= count:
            break
        chosen.append(x)
        chosen_ids.add(x["id"])
    return chosen[:count]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=None)
    parser.add_argument("--all", action="store_true", help="选择当前所有可见未解题目（忽略 --count）")
    parser.add_argument("--difficulty", default=None, help="逗号分隔，如 Easy,Medium；空=不限")
    parser.add_argument("--category", default=None, help="逗号分隔，如 WEB,PWN；空=全部")
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--pure-random", action="store_true", help="不做分类均衡")
    parser.add_argument("--strategy", choices=["stratified", "portfolio", "random", "easy"], default=None)
    parser.add_argument("--dry-run", action="store_true", help="只打印结果，不写 state/selection")
    parser.add_argument("--include-solved", action="store_true")
    parser.add_argument("--ids", default=None, help="直接指定 friendly_id/uuid，逗号分隔")
    args = parser.parse_args()

    C.setup_console()
    cfg = C.load_config()
    sel_cfg = cfg["selection"]
    catalog = C.load_catalog()
    if not catalog.get("items"):
        raise SystemExit("目录为空，先运行 python scripts/poll.py")

    difficulties = set(split_csv(args.difficulty)) if args.difficulty is not None else set(sel_cfg.get("difficulty") or [])
    categories = set(split_csv(args.category)) if args.category is not None else set(sel_cfg.get("categories") or [])
    exclude_solved = bool(sel_cfg.get("exclude_solved", True)) and not args.include_solved
    stratified = bool(sel_cfg.get("stratified", True)) and not args.pure_random
    strategy = args.strategy or sel_cfg.get("strategy") or ("stratified" if stratified else "random")
    seed = args.seed if args.seed is not None else sel_cfg.get("seed")
    rng = random.Random(seed)

    state = C.load_state()
    items = [
        x
        for x in catalog["items"]
        if x.get("is_visible", True)
        and not (exclude_solved and x.get("is_solved"))
        and (
            args.include_solved
            or state["challenges"].get(x["id"], {}).get("state") not in ("SOLVED", "FROZEN")
        )
        and (not difficulties or x.get("difficulty") in difficulties)
        and (not categories or x.get("category") in categories)
    ]
    by_id = {x["id"]: x for x in items}

    # count: 0（或 --all）= 当前所有可见未解题目
    select_all = args.all or (args.count is None and int(sel_cfg.get("count", 0) or 0) <= 0)
    count = len(items) if select_all else int(args.count or sel_cfg.get("count", 0) or 0)
    if count <= 0:
        count = len(items)

    if args.ids:
        wanted = split_csv(args.ids)
        chosen = []
        for key in wanted:
            hit = next(
                (
                    x
                    for x in items
                    if key in (x["id"], x.get("friendly_id"), x.get("name"))
                ),
                None,
            )
            if not hit:
                raise SystemExit(f"指定题目不在候选集: {key}")
            chosen.append(hit)
        chosen = chosen[:count]
    elif len(items) < count:
        raise SystemExit(f"候选只有 {len(items)} 道，不足 {count} 道；放宽 difficulty 过滤")
    elif strategy == "portfolio":
        quotas = sel_cfg.get("quotas") or {"high": 5, "mid": 3, "low": 2, "verylow": 0}
        chosen = pick_portfolio(items, count, quotas, rng)
    elif strategy == "random":
        chosen = rng.sample(items, count)
    elif stratified:
        groups: dict[str, list[dict]] = defaultdict(list)
        for item in items:
            groups[item.get("category") or "UNKNOWN"].append(item)
        for group in groups.values():
            rng.shuffle(group)
        keys = sorted(groups)
        chosen = []
        while len(chosen) < count and any(groups[k] for k in keys):
            for key in keys:
                if groups[key] and len(chosen) < count:
                    chosen.append(groups[key].pop())
    else:
        chosen = rng.sample(items, count)

    if args.dry_run:
        print(f"[dry-run] 已选 {len(chosen)} 道（seed={seed}, strategy={strategy}）：")
        print(f"{'friendly_id':<18} {'分类':<8} {'难度':<8} {'解出':>6}  名称")
        for item in chosen:
            print(
                f"{str(item.get('friendly_id')):<18} {str(item.get('category')):<8} "
                f"{str(item.get('difficulty')):<8} {str(item.get('solve_count')):>6}  {item.get('name')}"
            )
        return 0

    now = C.iso()
    for item in chosen:
        cid = item["id"]
        ch = state["challenges"].get(cid)
        if not ch:
            ch = {
                "id": cid,
                "friendly_id": item.get("friendly_id"),
                "name": item.get("name"),
                "category": item.get("category"),
                "difficulty": item.get("difficulty"),
                "points": item.get("points"),
                "solve_count": item.get("solve_count"),
                "has_container": bool(item.get("has_container")),
                "state": "NEW",
                "dir": str((C.PROBLEMS_DIR / str(item.get("friendly_id") or cid)).relative_to(C.ROOT)),
                "attempts": [],
                "created_at": now,
                "updated_at": now,
            }
            state["challenges"][cid] = ch
        elif ch.get("state") in ("SOLVED", "FROZEN"):
            continue
        ch["selected_at"] = now
    state["selection"] = [item["id"] for item in chosen]

    selection = {
        "created_at": now,
        "seed": seed,
        "count": len(chosen),
        "filters": {
            "strategy": strategy,
            "difficulty": sorted(difficulties),
            "categories": sorted(categories),
            "exclude_solved": exclude_solved,
            "stratified": stratified,
        },
        "challenges": chosen,
    }
    with C.state_lock("state"):
        C.atomic_write_json(C.STATE_DIR / "selection.json", selection)
        C.save_state(state)
        C.append_event("selection.created", count=len(chosen), seed=seed, strategy=strategy, ids=[x["friendly_id"] for x in chosen])

    print(f"已选 {len(chosen)} 道（seed={seed}, strategy={strategy}）：")
    print(f"{'friendly_id':<18} {'分类':<8} {'难度':<8} {'解出':>6}  名称")
    for item in chosen:
        print(
            f"{str(item.get('friendly_id')):<18} {str(item.get('category')):<8} "
            f"{str(item.get('difficulty')):<8} {str(item.get('solve_count')):>6}  {item.get('name')}"
        )
    print(f"\n选择写入 state/selection.json；题目状态已登记到 state/state.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
