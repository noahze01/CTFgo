# CTFgo — CTF 多平台 Agent 脚手架

主 agent 只做调度，子 agent 一题一 attempt 并发解题。  
项目本身只带**通用引擎 + 平台模板**；每场比赛用 `new_workspace.py` 生成一个临时 `workspaces/<platform>/`。

- 运维：[RUNBOOK.md](RUNBOOK.md)
- 平台接入：[PLATFORMS.md](PLATFORMS.md)
- 主 agent 行为：[prompts/main.md](prompts/main.md)
- MCP Streamable HTTP：[mcp/README.md](mcp/README.md)

工作目录：项目根目录（下文命令都在项目根目录执行）

## 0. 角色与原则

- 主 agent 只做调度：拉题、入库、派活、巡检、替换、验证、提交；**不自己解题**。
- 子 agent 一题一 attempt；主 agent 用 Agent 工具后台启动，`bind` agent id 后继续下一轮，不等待。
- 状态以磁盘为准；新会话不要依赖上一轮对话记忆。
- 平台代码只在 `workspaces/<platform>/adapter.py`，**不要写回 `scripts/`**。
- 48h 运行要求宿主机不休眠、ZCode 不退出。

## 1. 创建本次比赛的 workspace

```bash
cd <项目根目录>
python --version
python -c "import requests, yaml; print('core deps ok')"

# 默认按“全新未知平台”处理：generic 模板，不预设平台
python scripts/new_workspace.py --name <platform> --base-url https://<platform>

```

生成：

```text
workspaces/<platform>/
├── adapter.py       # 平台代码（模板需要补全 Adapter 方法）
├── config.yaml      # base_url/auth/策略
├── README.md
├── secrets/         # 放 cookie/CSRF/token
└── state/ raw/ problems/ logs/   # 运行后生成
```

然后把凭证放进 `workspaces/<platform>/secrets/`，并设置：

```bash
export CTF_CONFIG=workspaces/<platform>/config.yaml
```

`CTF_CONFIG` 是必填的；没有它会直接报错，不会默认去拉某个平台。

## 2. 新平台接入：写 adapter.py

平台差异只写在：

```text
workspaces/<platform>/adapter.py
```

没有自动探测/profile 生成流程。先把用户给的 curl、HAR 或 API 文档整理成四个方法：

- `list_challenges`
- `challenge_detail`
- `submit_request`
- `submit_flag`

接口约定见 [PLATFORMS.md](PLATFORMS.md)。接好后按顺序验收：

```bash
# 1. 列表能翻页
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/poll.py --json

# 2. 详情/附件能入库
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/ingest.py --challenge <fid>

# 3. 提交只做 dry-run
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/submit.py --challenge <fid> --dry-run
```

`poll.py` 报 `NotImplementedError` 表示 adapter 还没补完；HTTP 401/403 先更新 `secrets/`，不要改通用脚本。

## 3. 选题 + 入库

```bash
# 先预览：默认选当前所有可见未解题目
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/select.py --all --dry-run --strategy portfolio

# 正式全量选择 + 入库
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/select.py --all --strategy portfolio
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/ingest.py --all-new

# 只选固定数量或指定题目
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/select.py --count 10
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/select.py --ids <fid1>,<fid2>
```

说明：

- 默认目标是当前 catalog 中所有可见且未解的题。
- `selection.count: 0`（模板默认）等价于全部；`--all` 会忽略 `--count`。
- 每个 workspace 独立，`state/raw/problems` 不会串平台。
- 平台已解出的题会在 catalog 里标记 `is_solved`，select 默认排除；`poll.py` 会自动把 state 同步为 `SOLVED`。
- 需要手动回查单题时：`submit.py --challenge <fid> --recheck`。
- 切换平台只改 `CTF_CONFIG`，不改代码。

## 4. 看调度计划

```bash
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/monitor.py
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/cycle.py --mode hybrid
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/cycle.py --mode hybrid --json
```

重点看：

- `slots`：solver 槽
- `target_quota` / `deferred_target`：容器槽
- `actions`：dispatch / replace / verify / submit / cleanup-target / utility

## 5. 派活（主 agent 操作）

```bash
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/attempt.py start \
  --challenge <fid> --slot <n> \
  --strategy "<hint>" --save-prompt
```

拿到 `prompt.md` 后，用 Agent 工具：

- `subagent_type: general-purpose`
- `run_in_background: true`
- prompt：读取并严格执行该 `prompt.md`（位于 `<workspace>/problems/<fid>/attempts/aN/`）；只写该 attempt 目录；禁止公开题解；按返回格式结束。

启动后绑定：

```bash
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/attempt.py bind \
  --challenge <fid> --attempt <n> --agent-id <agent_id> --slot <n>
```

**不要在同一轮等待子 agent**；它可能跑 45–90 分钟。

## 6. 每轮巡检与收口

```bash
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/monitor.py
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/cycle.py --mode hybrid --json
```

- `replace`：先确认 agent 是否还活着（`SendMessage` 或等通知）；**HANDOFF ≠ 已停止**。
- `verify`：优先用平台提交判定；高价值/有歧义时才派 Verifier。
- solver 自己提交（练习场）：
  ```bash
  CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/submit.py \
    --attempt-dir workspaces/<platform>/problems/<fid>/attempts/aN --solver
  ```
  每 attempt 最多 3 次；accepted 自动写 `ACCEPTED.md`。
- 主 agent 提交：
  ```bash
  CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/submit.py --challenge <fid> --yes
  ```
- 容器清理（仅实现 target 的平台）：
  ```bash
  python workspaces/<platform>/target.py quota
  python workspaces/<platform>/target.py cleanup
  ```

## 7. 48h 周期运行

用 `CronCreate` 每 10 分钟唤醒主 agent，prompt 示例：

> 读取本项目的 `RUNBOOK.md` 和 `prompts/main.md`，使用本次比赛的 workspace（`CTF_CONFIG=workspaces/<platform>/config.yaml`），执行一轮：poll → select --all → ingest --all-new → monitor → cycle，按 actions 派活/替换/验证/提交，然后结束。不要等待子 agent。

每 60 分钟写一次检查点；每 6 小时检查 token、磁盘、失败率。

## 8. 模板入口

项目不保留常驻平台目录，只保留模板：

| 模板 | 位置 | 说明 |
|---|---|---|
| generic | `templates/workspace/` | 唯一模板：接口骨架 + config，AI 补 `adapter.py` |

## 9. 必读的坑

1. **CTF_CONFIG 必填**：不设置不会默认跑任何平台。
2. **workspace 是临时的**：`workspaces/` 整体被 gitignore，删了不影响项目。
3. **平台代码不写 scripts/**：只写 `workspaces/<platform>/adapter.py`。
4. **容器配额**：`targets.max_active`（0=平台 limit）+ `reserve`；被 deferred 时不要手动 start。
5. **动态 flag**：部分靶机 flag 按实例生成；读到后立即提交，Verifier 不得重启靶机。
6. **HANDOFF**：只是交接意图，agent 可能还在跑；确认停止再 close。
7. **OSINT**：默认禁止公开题解/官方 solution；只有主 agent 明确授权时例外。
8. **提交策略**：模板默认 `solver_submit: true`（练习场，solver 自己提交）；正式比赛改为 `false`，保留 `require_verifier`，或把 `solver_requires_verifier` 设为 `true`。
9. **凭证**：在 `workspaces/<platform>/secrets/`，不入库、不进 prompt、不截图外传。
10. **限流**：GET/HEAD 自动重试 429/5xx（`Retry-After` + 指数退避）；`poll.py`/`ingest.py` 限流退出码 3、HTTP 错误 4；`submit.py` 的 429 不计提交次数；靶机创建 429 时本轮容器题 deferred。

## 10. 文件地图

```text
README.md  RUNBOOK.md  PLATFORMS.md
scripts/             通用引擎 + adapter_base + mcp_client + new_workspace
mcp/                 MCP Streamable HTTP server（题目/详情/提交/靶机/配额）
prompts/             new_session/main/solver/verifier/scout/utility/platform_adapter
templates/
  workspace/         通用 adapter/config/README 模板
workspaces/<platform>/   每次比赛生成：adapter/config/README/secrets/state/raw/problems/logs
```

## 11. 新会话主 agent 启动语

见 [prompts/new_session.md](prompts/new_session.md)，直接复制文件里的代码块给新会话。  
以后改启动语只改 `prompts/new_session.md`，不要改 README。
