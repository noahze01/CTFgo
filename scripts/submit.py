#!/usr/bin/env python3
"""提交 flag。主 agent 模式默认需要 --yes/Verifier；solver 模式可即时拿到平台判定。

用法:
  python scripts/submit.py --challenge PCHAL-2026-0005 --flag 'flag{...}' --yes
  python scripts/submit.py --challenge PCHAL-2026-0005            # 读取最新 candidate_flag.txt
  python scripts/submit.py --challenge PCHAL-2026-0005 --dry-run

  # 子 agent 受限提交：只能交自己 attempt 的 flag，必须已有 solution.md，限次
  python scripts/submit.py --attempt-dir problems/PCHAL-2026-0005/attempts/a1 --solver
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402


def latest_flag(ch: dict) -> tuple[str | None, Path | None]:
    base = C.dir_for_challenge(ch)
    attempts = sorted(
        (p for p in (base / "attempts").glob("a*/candidate_flag.txt") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not attempts:
        return None, None
    return attempts[0].read_text(encoding="utf-8").strip(), attempts[0]


def verifier_ok(ch: dict, attempt: int | None) -> tuple[bool, str]:
    base = C.dir_for_challenge(ch)
    candidates = [base / "attempts" / f"a{attempt}" / "verify.json"] if attempt else sorted(
        (base / "attempts").glob("a*/verify.json")
    )
    for path in candidates:
        data = C.load_json(path)
        if data and str(data.get("verdict", "")).lower() in ("accept", "accepted", "pass", "ok"):
            return True, str(path)
    return False, ""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--challenge", default=None)
    parser.add_argument("--attempt-dir", default=None, help="solver 模式：problems/<fid>/attempts/aN")
    parser.add_argument("--solver", action="store_true", help="子 agent 受限提交模式")
    parser.add_argument("--flag", default=None)
    parser.add_argument("--flag-file", default=None)
    parser.add_argument("--attempt", type=int, default=None)
    parser.add_argument("--yes", action="store_true", help="确认提交（auto_submit=false 时必填）")
    parser.add_argument("--skip-verify", action="store_true", help="跳过 Verifier 产物检查")
    parser.add_argument("--skip-evidence", action="store_true", help="solver 模式跳过 solution.md 检查")
    parser.add_argument("--recheck", action="store_true", help="只回查平台 is_solved 并修正状态，不提交")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    C.setup_console()
    cfg = C.load_config()
    state = C.load_state()

    adir = None
    attempt_n = args.attempt
    if args.attempt_dir:
        adir = (Path(args.attempt_dir) if Path(args.attempt_dir).is_absolute() else C.ROOT / args.attempt_dir).resolve()
        if not adir.is_relative_to(C.PROBLEMS_DIR.resolve()) or adir.parent.name != "attempts" or not adir.name.startswith("a"):
            raise SystemExit(f"非法 attempt 目录: {adir}")
        try:
            attempt_n = int(adir.name[1:])
        except ValueError:
            raise SystemExit(f"无法解析 attempt 编号: {adir.name}")
        problem = C.load_json(adir.parent.parent / "problem.json") or {}
        detail = problem.get("detail") or {}
        cid_from_dir = detail.get("id")
        if not cid_from_dir:
            raise SystemExit(f"缺少 problem.json/detail.id: {adir.parent.parent}")
        args.challenge = cid_from_dir
        if not args.flag and not args.flag_file:
            candidate = adir / "candidate_flag.txt"
            if candidate.exists():
                args.flag_file = str(candidate)
        if args.solver and not args.skip_evidence:
            sol = adir / "solution.md"
            if not sol.exists() or sol.stat().st_size < 20:
                raise SystemExit("solver 提交前必须写 solution.md 证据（--skip-evidence 可跳过）")
        if args.solver:
            if not cfg["submission"].get("solver_submit", False):
                raise SystemExit("solver_submit=false：不允许子 agent 直接提交")
            if not cfg["submission"].get("solver_requires_verifier", False):
                args.skip_verify = True

    if not args.challenge:
        parser.error("--challenge 或 --attempt-dir 必填")
    cid, ch = C.find_challenge(state, args.challenge)

    if args.recheck:
        try:
            solved = C.get_adapter(cfg).is_solved(cid)
        except C.RateLimitError as exc:
            C.append_event("flag.recheck.rate_limited", id=cid, retry_after=exc.retry_after)
            wait = f"{exc.retry_after:.0f}s" if exc.retry_after is not None else "未知"
            print(f"[recheck] 平台限流，等待 {wait} 后重试", file=sys.stderr)
            return 3
        except C.HttpError as exc:
            C.append_event("flag.recheck.http_error", id=cid, status_code=exc.status_code)
            print(f"[recheck] 平台 HTTP {exc.status_code}，本轮停止", file=sys.stderr)
            return 4
        if solved:
            with C.state_lock("state"):
                ch["state"] = "SOLVED"
                ch["solved_at"] = ch.get("solved_at") or C.iso()
                ch["updated_at"] = C.iso()
                C.save_state(state)
                C.append_jsonl(
                    C.STATE_DIR / "submissions.jsonl",
                    {
                        "ts": C.iso(),
                        "challenge_id": cid,
                        "friendly_id": ch.get("friendly_id"),
                        "recheck": True,
                        "accepted": True,
                        "is_solved_after": True,
                    },
                )
                C.append_event("flag.recheck", id=cid, friendly_id=ch.get("friendly_id"), solved=True)
        print(f"[recheck] {ch.get('friendly_id')} is_solved={solved}; state={ch.get('state')}")
        return 0 if solved else 2

    if ch.get("state") == "SOLVED":
        print(f"[submit] {ch.get('friendly_id')} 状态已是 SOLVED，跳过。")
        return 0

    flag = (args.flag or "").strip()
    flag_path = None
    if not flag and args.flag_file:
        flag_path = Path(args.flag_file)
        flag = flag_path.read_text(encoding="utf-8").strip()
    if not flag:
        flag, flag_path = latest_flag(ch)
    if not flag:
        raise SystemExit("找不到 flag：传 --flag/--flag-file，或先让 solver 写 candidate_flag.txt")
    if "\n" in flag:
        flag = flag.splitlines()[0].strip()

    if not args.skip_verify and cfg["submission"].get("require_verifier", True):
        ok, path = verifier_ok(ch, args.attempt)
        if not ok:
            raise SystemExit("缺少 Verifier 的 accept 结论（verify.json）；先跑 verifier 或 --skip-verify")
        print(f"[submit] Verifier 通过: {path}")

    solver_allowed = args.solver and cfg["submission"].get("solver_submit", False)
    if not cfg["submission"].get("auto_submit", False) and not args.yes and not solver_allowed:
        raise SystemExit("auto_submit=false，需显式 --yes 才会真正提交")

    flag_hash = C.sha256_text(flag)
    submissions = C.STATE_DIR / "submissions.jsonl"
    solver_used = 0
    accepted_exists = None
    if submissions.exists():
        for line in submissions.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if rec.get("challenge_id") == cid and rec.get("accepted"):
                accepted_exists = rec
            if (
                args.solver
                and rec.get("challenge_id") == cid
                and rec.get("source") == "solver"
                and rec.get("attempt") == attempt_n
            ):
                solver_used += 1
    if accepted_exists:
        print(f"[submit] 已有 accepted 记录（{accepted_exists.get('ts')}），跳过。")
        if ch.get("state") != "SOLVED":
            ch["state"] = "SOLVED"
            ch["updated_at"] = C.iso()
            C.save_state(state)
        return 0
    max_subs = int(cfg["submission"].get("solver_max_submissions", 3))
    if args.solver and solver_used >= max_subs:
        raise SystemExit(
            f"attempt a{attempt_n} 已提交 {solver_used} 次，达到上限 {max_subs}；"
            "不要盲试，写 HANDOFF 换思路"
        )

    adapter = C.get_adapter(cfg)
    req = adapter.submit_request(cid, flag)
    url = req["url"]
    request_body = req["body"]

    if args.dry_run:
        redacted = dict(request_body)
        redacted[req.get("flag_key", "flag")] = "<flag>"
        print(json.dumps(
            {
                "dry_run": True,
                "url": url,
                "request_body": redacted,
                "challenge": ch.get("friendly_id"),
                "flag_sha256": flag_hash,
                "flag_source": str(flag_path) if flag_path else "--flag",
                "source": "solver" if args.solver else "main",
                "attempt": attempt_n,
            },
            ensure_ascii=False,
            indent=2,
        ))
        return 0

    try:
        result = adapter.submit_flag(cid, flag)
    except C.RateLimitError as exc:
        C.append_event(
            "flag.submit.rate_limited",
            id=cid,
            friendly_id=ch.get("friendly_id"),
            retry_after=exc.retry_after,
        )
        wait = f"{exc.retry_after:.0f}s" if exc.retry_after is not None else "未知"
        print(f"[submit] 平台限流，未提交成功；不要计次数，等待 {wait} 后重试", file=sys.stderr)
        return 3
    except C.HttpError as exc:
        C.append_event(
            "flag.submit.http_error",
            id=cid,
            friendly_id=ch.get("friendly_id"),
            status_code=exc.status_code,
        )
        print(f"[submit] 平台 HTTP {exc.status_code}，本轮停止；不要计次数", file=sys.stderr)
        return 4

    http_status = int(result.get("http_status") or 0)
    if http_status == 429:
        C.append_event("flag.submit.rate_limited", id=cid, friendly_id=ch.get("friendly_id"))
        print("[submit] 平台返回 429；未提交成功，不计次数，稍后重试", file=sys.stderr)
        return 3
    if http_status == 0 or http_status >= 500:
        C.append_event(
            "flag.submit.http_error",
            id=cid,
            friendly_id=ch.get("friendly_id"),
            status_code=http_status,
        )
        print(f"[submit] 平台 HTTP {http_status}；未提交成功，不计次数", file=sys.stderr)
        return 4
    payload = result.get("payload") or {}
    accepted = bool(result.get("accepted"))
    payload_data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else {}
    payload_accepted = accepted
    detail_ok = None
    try:
        detail_ok = adapter.is_solved(cid)
        accepted = accepted or detail_ok
    except Exception as exc:  # noqa: BLE001
        print(f"[submit] 回查 is_solved 失败: {exc}; 以提交响应为准", file=sys.stderr)

    record = {
        "ts": C.iso(),
        "challenge_id": cid,
        "friendly_id": ch.get("friendly_id"),
        "challenge": ch.get("name"),
        "flag_sha256": flag_hash,
        "http_status": http_status,
        "accepted": accepted,
        "source": "solver" if args.solver else "main",
        "attempt": attempt_n,
        "payload_accepted": payload_accepted,
        "is_solved_after": detail_ok,
        "response": payload,
    }
    with C.state_lock("state"):
        C.append_jsonl(submissions, record)
        if accepted:
            ch["state"] = "SOLVED"
            ch["solved_at"] = C.iso()
            ch["submitted_flag_sha256"] = flag_hash
            ch["updated_at"] = C.iso()
            if args.solver and adir:
                for att in ch.get("attempts") or []:
                    if att.get("n") == attempt_n:
                        att["status"] = "solved"
                        att["closed_at"] = C.iso()
                        att["note"] = "solver submit accepted"
                msg = ""
                if isinstance(payload, dict):
                    m = payload.get("message")
                    msg = str(m.get("key") if isinstance(m, dict) else m or "")
                (adir / "ACCEPTED.md").write_text(
                    "# ACCEPTED\n\n"
                    f"- challenge: {ch.get('friendly_id')} (`{cid}`)\n"
                    f"- attempt: a{attempt_n}\n"
                    f"- accepted_at: {C.iso()}\n"
                    f"- flag_sha256: {flag_hash}\n"
                    f"- platform: {msg}\n",
                    encoding="utf-8",
                    newline="\n",
                )
            C.save_state(state)
        C.append_event(
            "flag.submit",
            id=cid,
            friendly_id=ch.get("friendly_id"),
            accepted=accepted,
            http_status=http_status,
        )

    print(f"[submit] HTTP {http_status} accepted={accepted}")
    print(f"[submit] response: {json.dumps(payload, ensure_ascii=False)[:500]}")
    print(f"[submit] 记录: {submissions}")
    if args.solver:
        print(f"[submit] solver 剩余提交次数: {max(0, max_subs - (solver_used + 1))}")
    return 0 if accepted else 2


if __name__ == "__main__":
    raise SystemExit(main())
