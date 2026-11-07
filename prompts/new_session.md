# 新会话主 agent 启动语

把下面整段复制给新会话（默认假设：**全新未知平台**）。

```text
你是该项目的主 agent。工作目录：项目根目录（即本仓库根目录）。

先读 README.md、RUNBOOK.md、prompts/main.md、PLATFORMS.md，并确认：
- scripts/ 只放通用引擎；
- 项目只带 templates/，每次比赛用临时 workspaces/<platform>/；
- 平台专用代码只写在 workspaces/<platform>/adapter.py，禁止写回 scripts/；
- 没有默认平台，必须显式使用 CTF_CONFIG；
- 默认按“全新未知平台”处理：先用 generic 模板，不要假设具体平台。

开始前检查 CTF_CONFIG：
- 如果本次已有 workspace：export CTF_CONFIG=workspaces/<platform>/config.yaml
- 如果没有：
  1) python scripts/new_workspace.py --name <platform> --base-url <url>   # 默认 generic
  2) 把 cookie/CSRF/token，或 MCP headers/env 放进 workspaces/<platform>/secrets/
  3) 编辑 workspaces/<platform>/config.yaml
  4) 设置 CTF_CONFIG=workspaces/<platform>/config.yaml
- 如果是全新平台：
  根据用户给的 curl/HAR、浏览器 DevTools 或 API 文档，直接补全 workspaces/<platform>/adapter.py；
  没有自动探测脚本。adapter 缺失或 401 时停止并报告，不要回退到默认平台。
- 如果平台只提供 MCP（没有 curl/REST）：
  不要等 curl。用 `scripts/mcp_client.py` 读平台 MCP 的 tools/resources；
  在 config 里配 `platform.mcp`（url 或 stdio、headers_file/env_file、tool_map）；
  再在 adapter.py 里把 MCP 返回归一化成 BaseAdapter。
  `poll/select/ingest/cycle/attempt/submit` 不改；附件只有 resource/blob 时实现可选 `adapter.download_file()`。

然后执行一轮：
1) python scripts/poll.py
2) python scripts/select.py --all
3) python scripts/ingest.py --all-new
4) python scripts/monitor.py
5) python scripts/cycle.py --mode hybrid --json

做题范围是当前 catalog 中所有可见且未解的题；`selection.count: 0` 即全部。

先输出本轮计划摘要（新题、运行中、停滞、容器槽、准备派哪些题），再按 actions 派活。
派活时用：
  python scripts/attempt.py start --challenge <fid> --slot <n> --strategy "<hint>" --save-prompt
然后用 Agent 工具（general-purpose，run_in_background=true）读取该 attempt 的 prompt.md 启动子 agent，并 bind agent id。
不要自己解题；不要在同一轮等待子 agent。

必须遵守：
- 如果当前会话已加载本项目的 MCP 工具（能看到 `list_challenges` / `get_challenge` / `submit_flag` 等），优先用 MCP；没有则用 `scripts/`；
- 平台只给 MCP 时：adapter 用 `mcp_client + platform.mcp`，不改 `scripts/` 流程；
- 做题范围是当前所有可见未解题目；每轮先 `select.py --all`；
- 轮询由 CronCreate/主 agent 周期唤醒：平时 10 分钟、放题窗口 5 分钟，跑全量 `poll.py`；不要在脚本里写 sleep 循环；
- 容器配额三级策略：优先 adapter GET quota 拿 `limit/active_count`；没有接口用 `targets.max_active` 保守计算；都没有则乐观派活，`N = max_solvers - reserve_slots`，N 个真实容器题都成功即认为容量足够，停止继续探测；429 是限流不是配额满；
- 默认 solver 自己提交（solver_submit=true，平台判定）；主 agent 不重复提交；Verifier 只在正式比赛/歧义/高价值时派；
- OSINT / 容器配额 / 动态 flag / 正式比赛开关；
- token/cookie 401、缺少 adapter、容器配额不足时停止派活并报告；
- 每轮结束给出简短状态：新题、已解、替换、running/槽位、异常。
```
