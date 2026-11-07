#!/usr/bin/env python3
"""增量轮询题目列表，维护 state/catalog.json，检测新放题。

用法:
  python scripts/poll.py            # 全量扫描（33 页，约 10s）
  python scripts/poll.py --quick    # 只扫第 1 页和最后 1 页
  python scripts/poll.py --json
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402


def fetch_all(cfg, quick: bool) -> tuple[list[dict], int, int]:
    first = C.list_challenges(cfg, page=1)
    total = int(first["pagination"]["total"])
    page_size = int(first["pagination"]["page_size"])
    pages = max(1, math.ceil(total / page_size))
    wanted = [1, pages] if quick else list(range(1, pages + 1))

    items: dict[str, dict] = {}
    for page in wanted:
        if page == 1:
            payload = first
        else:
            payload = C.list_challenges(cfg, page=page)
        for item in payload.get("data", []):
            items[item["id"]] = C.minimal_item(item)
        if page != wanted[-1]:
            delay = float(cfg["poll"].get("page_delay_seconds", 0.15))
            time.sleep(delay + random.uniform(0.0, delay * 0.5))
    return list(items.values()), total, pages


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--quick", action="store_true", help="只扫首页+末页")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--no-snapshot", action="store_true")
    args = parser.parse_args()

    C.setup_console()
    cfg = C.load_config()
    C.ensure_dirs()

    previous = C.load_catalog()
    prev_items = {x["id"]: x for x in previous.get("items", [])}
    is_baseline = not prev_items

    with C.state_lock("state"):
        quick = args.quick and not is_baseline
        try:
            items, total, pages = fetch_all(cfg, quick)
        except C.RateLimitError as exc:
            C.append_event("poll.rate_limited", retry_after=exc.retry_after, error=str(exc))
            summary = {
                "fetched_at": C.iso(),
                "rate_limited": True,
                "retry_after": exc.retry_after,
                "error": str(exc),
            }
            if args.json:
                print(json.dumps(summary, ensure_ascii=False, indent=2))
            else:
                wait = f"{exc.retry_after:.0f}s" if exc.retry_after is not None else "未知"
                print(f"[poll] 平台限流，本轮停止；建议等待 {wait} 后重试")
            return 3
        except C.HttpError as exc:
            C.append_event("poll.http_error", status_code=exc.status_code, error=str(exc))
            summary = {
                "fetched_at": C.iso(),
                "http_error": True,
                "status_code": exc.status_code,
                "error": str(exc),
            }
            if args.json:
                print(json.dumps(summary, ensure_ascii=False, indent=2))
            else:
                print(f"[poll] 平台错误 HTTP {exc.status_code}，本轮停止")
            return 4
        scanned = {x["id"]: x for x in items}
        if quick:
            # 快速扫描只覆盖首末页；与旧目录合并，避免把未扫描的题误判为下架
            current = dict(prev_items)
            current.update(scanned)
        else:
            current = scanned

        # 平台列表的 is_solved 是最终事实：自动把本地状态同步为 SOLVED
        state = C.load_state()
        solved_synced = []
        for cid, ch in state.get("challenges", {}).items():
            item = current.get(cid) or {}
            if item.get("is_solved") and ch.get("state") != "SOLVED":
                ch["state"] = "SOLVED"
                ch["solved_at"] = C.iso()
                ch["updated_at"] = C.iso()
                ch["solved_source"] = "platform"
                solved_synced.append(ch.get("friendly_id") or cid)
        if solved_synced:
            C.save_state(state)
            C.append_event("challenge.solved_platform", ids=solved_synced)

        new_ids = [] if is_baseline else sorted(set(scanned) - set(prev_items))
        gone_ids = [] if (is_baseline or quick) else sorted(set(prev_items) - set(scanned))
        # 旧目录若明显不完整（例如上次 --quick 被中断），本次视为重建，避免把几千道旧题误报为新题
        rebuilt = False
        if not is_baseline and not quick and prev_items and len(prev_items) < int(total * 0.9):
            rebuilt = True
            new_ids = []
        updated_ids = [
            cid
            for cid in scanned.keys() & prev_items.keys()
            if (scanned[cid].get("updated_at") or "") != (prev_items[cid].get("updated_at") or "")
        ]

        catalog = {
            "fetched_at": C.iso(),
            "practice_id": cfg["platform"].get("practice_id") or cfg["platform"].get("competition_id") or "",
            "total": total,
            "pages_scanned": pages,
            "quick": quick,
            "items": sorted(current.values(), key=lambda x: (x.get("category") or "", x.get("friendly_id") or "")),
        }
        C.save_catalog(catalog)

        changed = new_ids or gone_ids or is_baseline or rebuilt
        if changed and not args.no_snapshot:
            stamp = C.now_local().strftime("%Y%m%d-%H%M%S")
            snap = C.RAW_DIR / f"catalog-{stamp}.json.gz"
            with gzip.open(snap, "wt", encoding="utf-8") as f:
                json.dump(catalog, f, ensure_ascii=False)
        else:
            snap = None

        if is_baseline:
            C.append_event("poll.baseline", total=total, pages=pages)
        else:
            C.append_event(
                "poll",
                total=total,
                new=len(new_ids),
                gone=len(gone_ids),
                updated=len(updated_ids),
                quick=quick,
                rebuilt=rebuilt,
            )
            for cid in new_ids:
                item = current[cid]
                C.append_event(
                    "challenge.new",
                    id=cid,
                    friendly_id=item.get("friendly_id"),
                    name=item.get("name"),
                    category=item.get("category"),
                    difficulty=item.get("difficulty"),
                )
            for cid in gone_ids:
                C.append_event("challenge.gone", id=cid)

        summary = {
            "fetched_at": catalog["fetched_at"],
            "baseline": is_baseline,
            "total": total,
            "scanned": len(scanned),
            "catalog_size": len(current),
            "pages_scanned": pages,
            "quick": quick,
            "rebuilt": rebuilt,
            "new": [
                {k: current[cid].get(k) for k in ("id", "friendly_id", "name", "category", "difficulty")}
                for cid in new_ids
            ],
            "gone": gone_ids,
            "updated_count": len(updated_ids),
            "solved_synced": solved_synced,
            "snapshot": str(snap) if snap else None,
        }

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        mode = "基线" if is_baseline else "增量"
        print(
            f"[poll:{mode}] total={total} scanned={len(scanned)} catalog={len(current)} "
            f"pages={pages} quick={quick}"
        )
        if rebuilt:
            print("旧目录不完整，本次执行重建；不把历史题目计入新题。")
        if solved_synced:
            print(f"平台已解同步 {len(solved_synced)} 道: {', '.join(solved_synced)}")
        if new_ids:
            print(f"新题 {len(new_ids)} 道：")
            for cid in new_ids:
                it = current[cid]
                print(f"  + {it.get('friendly_id')} [{it.get('category')}/{it.get('difficulty')}] {it.get('name')}")
        else:
            print("无新题。")
        if gone_ids:
            print(f"下架/不可见 {len(gone_ids)} 道。")
        if snap:
            print(f"快照: {snap}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
