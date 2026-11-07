#!/usr/bin/env python3
"""创建一次性平台 workspace（项目只保留一个通用模板）。

用法:
  python scripts/new_workspace.py --name myctf --base-url https://...
"""
from __future__ import annotations

import argparse
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_DIR = ROOT / "templates" / "workspace"
DEFAULT_BASE = "https://<platform>"


def render(text: str, name: str, base_url: str) -> str:
    text = text.replace("{{PLATFORM_NAME}}", name)
    text = text.replace("{{TEMPLATE_NAME}}", "generic")
    text = text.replace("{{BASE_URL}}", base_url)
    text = text.replace("{{PRACTICE_ID}}", "<practice_id>")
    return text


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True, help="workspace 名，如 myctf-2026")
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    name = re.sub(r"[^A-Za-z0-9._-]+", "-", args.name).strip("-")
    if not name:
        raise SystemExit("非法 workspace 名")
    if not TEMPLATE_DIR.exists():
        raise SystemExit(f"模板不存在: {TEMPLATE_DIR}")

    target = ROOT / "workspaces" / name
    if target.exists() and ((target / "adapter.py").exists() or (target / "config.yaml").exists()) and not args.force:
        raise SystemExit(f"workspace 已存在且已有代码/配置: {target}（--force 覆盖，secrets 不会被删）")

    base_url = (args.base_url or DEFAULT_BASE).rstrip("/")
    target.mkdir(parents=True, exist_ok=True)
    (target / "secrets").mkdir(exist_ok=True)

    copied = []
    for src in TEMPLATE_DIR.rglob("*"):
        if not src.is_file():
            continue
        rel = src.relative_to(TEMPLATE_DIR)
        if "__pycache__" in rel.parts or src.suffix.lower() in (".pyc", ".pyo"):
            continue
        dst = target / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.suffix.lower() in (".py", ".md", ".yaml", ".yml", ".txt", ".json"):
            text = src.read_text(encoding="utf-8")
            dst.write_text(
                render(text, name, base_url),
                encoding="utf-8",
                newline="\n",
            )
        else:
            shutil.copy2(src, dst)
        copied.append(rel.as_posix())

    print(f"[new] workspaces/{name} (template=generic)")
    print(f"[new] files: {', '.join(copied)}")
    print(f"[new] config: workspaces/{name}/config.yaml")
    print(f"[new] secrets: workspaces/{name}/secrets/")
    print("")
    print("下一步：")
    print(f"  1. 把 cookie/CSRF/token 放进 workspaces/{name}/secrets/")
    print(f"  2. 编辑 workspaces/{name}/config.yaml（base_url/auth/flag_hint）")
    print(f"  3. 补全 workspaces/{name}/adapter.py 的 Adapter 方法（唯一需要写的平台代码）")
    print("  4. 用平台文档/浏览器 DevTools 确认 list/detail/submit 端点与字段，写入 adapter.py")
    print(f"  最后: CTF_CONFIG=workspaces/{name}/config.yaml python scripts/poll.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
