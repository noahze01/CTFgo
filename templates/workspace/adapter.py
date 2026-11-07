"""平台 adapter 模板：由 new_workspace.py 复制到 workspaces/<platform>/adapter.py。

补全下面 5 个方法即可接入新平台；有容器题再加 target 方法。
"""
from __future__ import annotations

from typing import Any

from adapter_base import BaseAdapter

# 建议：GET/HEAD 用 adapter_base.request_with_retry（自动处理 429/5xx、Retry-After）；
# POST 不自动重试，429 会抛 RateLimitError，由 submit.py / attempt.py 处理。
# 平台只提供 MCP 时用 scripts/mcp_client.py，见 prompts/platform_adapter.md。


class Adapter(BaseAdapter):
    name = "{{PLATFORM_NAME}}"
    supports_targets = False
    flag_key = "flag"          # 提交 body 里 flag 的字段名，如 submission

    def list_challenges(self, page: int = 1, page_size: int | None = None, **filters: Any) -> dict:
        """返回 {"data": [统一 Challenge], "pagination": {"current","page_size","total"}}。"""
        raise NotImplementedError("实现平台题目列表")

    def challenge_detail(self, cid: str) -> dict:
        """返回统一 detail：id/name/category/description/files/is_solved/has_container。"""
        raise NotImplementedError("实现题目详情")

    def submit_request(self, cid: str, flag: str) -> dict:
        """构造提交请求（dry-run 用）：{"url","method","body","flag_key"}。"""
        raise NotImplementedError("实现提交请求模板")

    def submit_flag(self, cid: str, flag: str) -> dict:
        """真实提交：{"http_status","payload","accepted","message"}。"""
        raise NotImplementedError("实现提交")

    # 可选：有容器题时实现
    # supports_targets = True
    # def ensure_target(self, cid: str, state: dict) -> dict: ...
    # def target_quota(self, state: dict) -> dict: ...
