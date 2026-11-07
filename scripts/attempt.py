#!/usr/bin/env python3
"""管理解题 attempt 生命周期：start / close / list。

用法:
  python scripts/attempt.py start --challenge PCHAL-2026-0005 --slot 1 --strategy "先 binwalk"
  python scripts/attempt.py start --challenge PCHAL-2026-0005 --slot 1 --print-prompt
  python scripts/attempt.py close --challenge PCHAL-2026-0005 --attempt 1 --status stalled --note "无进展"
  python scripts/attempt.py list
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402


def get_attempt(ch: dict, n: int) -> dict | None:
    for att in ch.get("attempts") or []:
        if att.get("n") == n:
            return att
    return None


def target_summary(ch: dict) -> str:
    t = ch.get("target") or {}
    if not t:
        return "（无靶机信息）"
    urls = t.get("access_urls") or []
    url_txt = "; ".join(f"{u.get('type')}:{u.get('url')}{' (TLS)' if u.get('nc_ssl') else ''}" for u in urls)
    if not url_txt:
        url_txt = t.get("access_url") or "（无地址）"
    return f"status={t.get('status')} {url_txt} 到期={t.get('expires_at')}"


def render_prompt(cfg: dict, ch: dict, att: dict, adir: Path, task_file: Path, strategy: str) -> str:
    template_path = C.ROOT / "prompts" / "solver.md"
    if not template_path.exists():
        raise SystemExit(f"缺少提示词模板: {template_path}")
    text = template_path.read_text(encoding="utf-8")
    prev = sorted(adir.parent.glob("a*/HANDOFF.md"))
    prev = [p for p in prev if p.parent != adir]
    replacements = {
        "{{ROOT}}": str(C.ROOT),
        "{{FRIENDLY_ID}}": str(ch.get("friendly_id")),
        "{{CHALLENGE_ID}}": str(ch.get("id")),
        "{{NAME}}": str(ch.get("name")),
        "{{CATEGORY}}": str(ch.get("category")),
        "{{DIFFICULTY}}": str(ch.get("difficulty")),
        "{{DIR}}": str(adir.relative_to(C.ROOT)),
        "{{ATTEMPT}}": str(att["n"]),
        "{{BUDGET_MIN}}": str(att["budget_min"]),
        "{{STRATEGY}}": strategy or "自由发挥，但先做最小可行验证",
        "{{TASK_FILE}}": str(task_file.relative_to(C.ROOT)),
        "{{PREV_HANDOFF}}": str(prev[-1].relative_to(C.ROOT)) if prev else "（无，这是第一次尝试）",
        "{{FLAG_HINT}}": (cfg.get("prompts") or {}).get(
            "flag_hint", "按题目描述/平台要求；不要假设固定前缀"
        ),
        "{{TARGET_INFO}}": target_summary(ch) + (f"；详见 {ch.get('dir')}/target.md" if ch.get("target") else ""),
        "{{SOLVER_SUBMIT}}": "true" if cfg.get("submission", {}).get("solver_submit") else "false",
    }
    for k, v in replacements.items():
        text = text.replace(k, v)
    return text


def cmd_start(cfg: dict, state: dict, args) -> int:
    cid, ch = C.find_challenge(state, args.challenge)
    if ch.get("state") == "SOLVED" and not args.force:
        raise SystemExit(f"{ch.get('friendly_id')} 已解出，拒绝新尝试（--force 可覆盖）")
    running = [a for a in ch.get("attempts") or [] if a.get("status") == "running"]
    if running and not args.force:
        raise SystemExit(f"{ch.get('friendly_id')} 已有运行中的 attempt a{running[0]['n']}，先 close 或 --force")

    n = max([a.get("n", 0) for a in ch.get("attempts") or []], default=0) + 1
    base = C.dir_for_challenge(ch)
    adir = base / "attempts" / f"a{n}"
    (adir / "work").mkdir(parents=True, exist_ok=True)

    budget = args.budget or C.budget_for(cfg, ch.get("category") or "MISC")
    adapter = C.get_adapter(cfg)
    if ch.get("has_container") and cfg.get("targets", {}).get("auto_ensure", True):
        if not getattr(adapter, "supports_targets", False):
            raise SystemExit(f"{ch.get('friendly_id')} 需要靶机，但 adapter {getattr(adapter, 'name', '?')} 不支持 target API")
        try:
            adapter.ensure_target(cid, state)
        except C.RateLimitError as exc:
            wait = f"{exc.retry_after:.0f}s" if exc.retry_after is not None else "未知"
            raise SystemExit(
                f"{ch.get('friendly_id')} 靶机创建被限流（429），建议等待 {wait}；"
                "本轮不要继续派容器题"
            )
        except C.HttpError as exc:
            raise SystemExit(
                f"{ch.get('friendly_id')} 靶机创建 HTTP {exc.status_code}，本轮暂停容器题"
            )
        except Exception as exc:  # noqa: BLE001
            raise SystemExit(f"{ch.get('friendly_id')} 靶机启动失败，暂不派活: {type(exc).__name__}: {exc}")
    if ch.get("target"):
        (base / "target.md").write_text(
            "# 靶机信息\n\n"
            f"- 状态/地址: {target_summary(ch)}\n\n"
            "## raw\n\n"
            "```json\n"
            f"{json.dumps(ch['target'], ensure_ascii=False, indent=2)}\n"
            "```\n",
            encoding="utf-8",
            newline="\n",
        )
    now = C.iso()
    att = {
        "n": n,
        "status": "running",
        "slot": args.slot,
        "agent": args.agent or (f"solver-{args.slot}" if args.slot else "solver"),
        "strategy": args.strategy,
        "started_at": now,
        "budget_min": budget,
        "deadline": C.iso(C.now_local() + timedelta(minutes=budget)),
    }
    ch.setdefault("attempts", []).append(att)
    ch["state"] = "RUNNING"
    ch["updated_at"] = now

    task_file = adir / "task.md"
    prev = sorted([p for p in (base / "attempts").glob("a*/HANDOFF.md") if p.parent != adir])
    task = [
        f"# 任务卡：{ch.get('name')}",
        "",
        f"- friendly_id: `{ch.get('friendly_id')}`",
        f"- uuid: `{ch.get('id')}`",
        f"- 分类/难度: {ch.get('category')} / {ch.get('difficulty')}",
        f"- 本次尝试: a{n}，预算 {budget} 分钟，截止 {att['deadline']}",
        f"- 本次策略: {args.strategy or '自行决定'}",
        f"- 题目目录: `{base.relative_to(C.ROOT)}`",
        f"- 工作目录: `{adir.relative_to(C.ROOT)}`",
        "",
        "## 开始前必须读",
        "",
        f"1. `{(base / 'description.md').relative_to(C.ROOT)}`",
        f"2. `{(base / 'problem.json').relative_to(C.ROOT)}` 中的 detail",
    ]
    if prev:
        task += ["", f"3. 上一次交接: `{prev[-1].relative_to(C.ROOT)}`"]
    if ch.get("has_container"):
        task += [
            "",
            "## 靶机",
            "",
            f"- 信息文件: `{(base / 'target.md').relative_to(C.ROOT)}`",
            f"- 状态/地址: {target_summary(ch)}",
            "- 注意 `nc_ssl=true` 时连接需要 TLS",
        ]
    task += [
        "",
        "## 附件",
        "",
        f"- 原始文件: `{(base / 'files').relative_to(C.ROOT)}/`",
        f"- 自动解压: `{(base / 'files' / 'extracted').relative_to(C.ROOT)}/`（若有）",
        "",
        "## 交付规则",
        "",
        "- 每 5 分钟更新 `heartbeat.json`；每完成一个实验追加 `notes.md`",
        "- 有候选 flag 写 `candidate_flag.txt` + `solution.md`；提交规则以 prompt.md 为准，禁止盲试",
        "- 连续 15 分钟无实质进展：写 `HANDOFF.md` 并提前返回",
        "",
    ]
    task_file.write_text("\n".join(task), encoding="utf-8", newline="\n")
    C.atomic_write_json(adir / "attempt.json", att)
    C.save_state(state)
    C.append_event(
        "attempt.start",
        id=cid,
        friendly_id=ch.get("friendly_id"),
        attempt=n,
        slot=args.slot,
        strategy=args.strategy,
        budget_min=budget,
    )

    print(f"[start] {ch.get('friendly_id')} attempt=a{n} dir={adir.relative_to(C.ROOT)} budget={budget}m")
    print(f"[start] task={task_file.relative_to(C.ROOT)}")
    prompt = render_prompt(cfg, ch, att, adir, task_file, args.strategy)
    if args.save_prompt:
        prompt_file = adir / "prompt.md"
        prompt_file.write_text(prompt, encoding="utf-8", newline="\n")
        print(f"[start] prompt={prompt_file.relative_to(C.ROOT)}")
    if args.print_prompt:
        print("\n===== SOLVER PROMPT =====\n")
        print(prompt)
    return 0


def cmd_close(cfg: dict, state: dict, args) -> int:
    cid, ch = C.find_challenge(state, args.challenge)
    att = get_attempt(ch, args.attempt)
    if not att:
        raise SystemExit(f"{ch.get('friendly_id')} 没有 attempt a{args.attempt}")
    if att.get("status") != "running" and not args.force:
        raise SystemExit(f"attempt a{args.attempt} 已是 {att.get('status')}，--force 可覆盖")
    valid = {"solved", "stalled", "failed", "dead", "abandoned"}
    if args.status not in valid:
        raise SystemExit(f"status 必须是 {sorted(valid)}")

    now = C.now_local()
    att.update({"status": args.status, "closed_at": C.iso(now), "note": args.note})
    if args.flag:
        flag = args.flag.strip()
        adir = C.dir_for_challenge(ch) / "attempts" / f"a{args.attempt}"
        adir.mkdir(parents=True, exist_ok=True)
        (adir / "candidate_flag.txt").write_text(flag + "\n", encoding="utf-8")
        att["flag_sha256"] = C.sha256_text(flag)

    if args.status == "solved":
        ch["state"] = "SOLVED" if args.verified else "VERIFYING"
        ch["solved_at"] = C.iso(now)
    else:
        attempts = ch.get("attempts") or []
        max_attempts = int(cfg["limits"]["max_attempts_per_challenge"])
        if args.no_retry or len(attempts) >= max_attempts:
            ch["state"] = "FROZEN"
            ch["frozen_at"] = C.iso(now)
        else:
            ch["state"] = "COLD"
            ch["cold_until"] = C.iso(now + timedelta(minutes=int(cfg["limits"]["cold_retry_minutes"])))
    ch["updated_at"] = C.iso(now)
    C.save_state(state)
    C.append_event(
        "attempt.close",
        id=cid,
        friendly_id=ch.get("friendly_id"),
        attempt=args.attempt,
        status=args.status,
        note=args.note,
        challenge_state=ch["state"],
    )
    print(f"[close] {ch.get('friendly_id')} a{args.attempt} -> {args.status}; challenge={ch['state']}")
    return 0


def cmd_bind(cfg: dict, state: dict, args) -> int:
    cid, ch = C.find_challenge(state, args.challenge)
    att = get_attempt(ch, args.attempt)
    if not att:
        raise SystemExit(f"{ch.get('friendly_id')} 没有 attempt a{args.attempt}")
    att["agent_id"] = args.agent_id
    att["slot"] = args.slot or att.get("slot")
    att["bound_at"] = C.iso()
    ch["updated_at"] = C.iso()
    C.save_state(state)
    C.append_event("attempt.bind", id=cid, friendly_id=ch.get("friendly_id"), attempt=args.attempt, agent_id=args.agent_id)
    print(f"[bind] {ch.get('friendly_id')} a{args.attempt} -> {args.agent_id}")
    return 0


def cmd_abort(cfg: dict, state: dict, args) -> int:
    cid, ch = C.find_challenge(state, args.challenge)
    att = get_attempt(ch, args.attempt)
    if not att:
        raise SystemExit(f"{ch.get('friendly_id')} 没有 attempt a{args.attempt}")
    adir = (C.dir_for_challenge(ch) / "attempts" / f"a{args.attempt}").resolve()
    attempts_root = (C.dir_for_challenge(ch) / "attempts").resolve()
    if not adir.is_relative_to(attempts_root):
        raise SystemExit(f"拒绝删除越界路径: {adir}")
    if (adir / "candidate_flag.txt").exists() and not args.force:
        raise SystemExit("该 attempt 已有候选 flag，拒绝 abort；请走 close/verify 流程")
    ch["attempts"] = [a for a in ch.get("attempts") or [] if a.get("n") != args.attempt]
    if not ch["attempts"]:
        ch["state"] = "INGESTED" if ch.get("ingested_at") else "NEW"
    ch["updated_at"] = C.iso()
    shutil.rmtree(adir, ignore_errors=True)
    C.save_state(state)
    C.append_event("attempt.abort", id=cid, friendly_id=ch.get("friendly_id"), attempt=args.attempt)
    print(f"[abort] {ch.get('friendly_id')} a{args.attempt} 已移除; challenge={ch['state']}")
    return 0


def cmd_list(cfg: dict, state: dict, args) -> int:
    rows = []
    for cid, ch in state.get("challenges", {}).items():
        for att in ch.get("attempts") or []:
            rows.append((ch.get("friendly_id"), ch.get("state"), att.get("n"), att.get("status"), att.get("slot"), att.get("strategy")))
    if not rows:
        print("没有 attempt。")
        return 0
    print(f"{'题目':<18} {'题目状态':<12} {'a':>2} {'attempt状态':<10} {'槽':>2}  策略")
    for r in rows:
        print(f"{str(r[0]):<18} {str(r[1]):<12} {r[2]:>2} {str(r[3]):<10} {str(r[4]):>2}  {r[5] or ''}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_start = sub.add_parser("start")
    p_start.add_argument("--challenge", required=True)
    p_start.add_argument("--slot", type=int, default=0)
    p_start.add_argument("--agent", default=None)
    p_start.add_argument("--strategy", default="")
    p_start.add_argument("--budget", type=int, default=0)
    p_start.add_argument("--print-prompt", action="store_true")
    p_start.add_argument("--save-prompt", action="store_true")
    p_start.add_argument("--force", action="store_true")

    p_close = sub.add_parser("close")
    p_close.add_argument("--challenge", required=True)
    p_close.add_argument("--attempt", type=int, required=True)
    p_close.add_argument("--status", required=True)
    p_close.add_argument("--note", default="")
    p_close.add_argument("--flag", default=None)
    p_close.add_argument("--verified", action="store_true")
    p_close.add_argument("--no-retry", action="store_true")
    p_close.add_argument("--force", action="store_true")

    p_bind = sub.add_parser("bind")
    p_bind.add_argument("--challenge", required=True)
    p_bind.add_argument("--attempt", type=int, required=True)
    p_bind.add_argument("--agent-id", required=True)
    p_bind.add_argument("--slot", type=int, default=0)

    p_abort = sub.add_parser("abort")
    p_abort.add_argument("--challenge", required=True)
    p_abort.add_argument("--attempt", type=int, required=True)
    p_abort.add_argument("--force", action="store_true")

    sub.add_parser("list")

    args = parser.parse_args()
    C.setup_console()
    cfg = C.load_config()
    with C.state_lock("state"):
        state = C.load_state()
        if args.cmd == "start":
            return cmd_start(cfg, state, args)
        if args.cmd == "close":
            return cmd_close(cfg, state, args)
        if args.cmd == "bind":
            return cmd_bind(cfg, state, args)
        if args.cmd == "abort":
            return cmd_abort(cfg, state, args)
        return cmd_list(cfg, state, args)


if __name__ == "__main__":
    raise SystemExit(main())
