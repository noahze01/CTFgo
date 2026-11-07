# RUNBOOK — CTF 48h 调度系统

目标：主 agent 周期唤醒做调度，子 agent 并发解题；状态全部落盘，重启可恢复。

## 1. 目录

```
ccscd/
├── workspaces/<platform>/config.yaml        # 平台、并发、预算、阈值
├── RUNBOOK.md               # 本文件
├── templates/workspace/     # 唯一通用模板（adapter 骨架 + config + README）
├── scripts/
│   ├── new_workspace.py     # 生成本次比赛 workspace
│   ├── common.py            # 公共库：workspace/状态/锁
│   ├── poll.py              # 增量拉题
│   ├── select.py            # 随机选题（默认分类均衡）
│   ├── ingest.py            # 详情+附件+安全解压
│   ├── adapter_base.py      # 平台接口（BaseAdapter）
│   ├── mcp_client.py        # 平台只提供 MCP 时的同步客户端
│   ├── attempt.py           # attempt 生命周期（start/bind/close/list）
│   ├── monitor.py           # 心跳/停滞巡检
│   ├── cycle.py             # 生成调度计划（只读）
│   └── submit.py            # 幂等提交 + 回查 is_solved
├── prompts/                 # 主/Scout/Solver/Verifier/Utility 提示词
├── workspaces/<platform>/
│   ├── adapter.py           # 平台专用 Adapter 类
│   ├── config.yaml          # 平台配置
│   ├── target.py / poll.py  # 可选平台工具
│   ├── secrets/             # 本平台 token/cookie
│   ├── state/
│   │   ├── state.json       # 唯一事实来源
│   │   ├── catalog.json     # 平台题目目录快照
│   │   ├── selection.json   # 本轮选题
│   │   ├── monitor.json     # 最近一次巡检
│   │   ├── events.jsonl     # 决策/事件日志
│   │   └── submissions.jsonl
│   ├── problems/<friendly_id>/
│   │   ├── problem.json  description.md
│   │   ├── files/  files/extracted/
│   │   └── attempts/aN/{task.md,notes.md,heartbeat.json,work/,
│   │                     candidate_flag.txt,solution.md,HANDOFF.md,verify.json}
│   ├── raw/                 # 目录快照（仅变化时）
│   └── logs/                # 检查点
```

`workspace` 由 `config.yaml` 指定；每次比赛用 `new_workspace.py` 生成 `workspaces/<platform>/config.yaml`。下文出现的 `state/`、`problems/`、`raw/` 均指当前 workspace 下的对应目录。

## 2. 快速开始

```bash
cd <项目根目录>

# 1. 为本次比赛生成临时 workspace（项目本身不带常驻平台目录）
python scripts/new_workspace.py --name <platform> --base-url <url>   # 默认 generic（未知平台）

# 2. 放好 secrets，编辑 config.yaml 后激活
export CTF_CONFIG=workspaces/<platform>/config.yaml

# 3. 跑一轮
python scripts/poll.py
python scripts/select.py --all
python scripts/ingest.py
python scripts/monitor.py
python scripts/cycle.py --mode hybrid
```

主 agent 的一轮操作见 `prompts/main.md`。

## 3. 平台接口

`scripts/` 不直接调用任何平台 API。当前 workspace 的 `adapter.py` 负责：

- `list_challenges` / `challenge_detail` / `download_session`
- `submit_request` / `submit_flag` / `is_solved`
- 可选：`supports_targets` / `ensure_target` / `target_quota`

平台细节（端点、鉴权、字段、已知坑）见各 workspace：

- 项目只提供 `templates/workspace/` 一个通用模板；
- 每个平台都在 `workspaces/<platform>/adapter.py` 实现（参考 `PLATFORMS.md` 的 adapter 契约）。

通用约束：

- 提交是否 accepted 由 adapter 判定，平台响应字段以对应 workspace README 为准。
- 附件下载鉴权由 `adapter.download_session()` 决定；不要把 Bearer/token 发给第三方 CDN。
- 401/429 由 adapter 抛出，主 agent 停止派活或退避，不在通用脚本里写平台特例。
- GET/HEAD 统一用 `adapter_base.request_with_retry()`：429/5xx 按 `Retry-After` + 指数退避；POST 不自动重试。配置见 `http.max_retries/base_delay_seconds/max_delay_seconds`。

## 4. 状态机

```
NEW → INGESTED → QUEUED(可选) → RUNNING → VERIFYING → SOLVED
                                  │
                                  ├→ COLD（可重试，cold_until）
                                  └→ FROZEN（3 次失败/人工冻结）
```

阈值（`workspaces/<platform>/config.yaml`）：

| 项 | 默认 |
|---|---|
| 心跳间隔 | 5 分钟（子 agent 写） |
| 心跳超时 | 15 分钟 → 判定 stalled |
| 无产物超时 | 25 分钟 → 判定 no_progress |
| 单次预算 | MISC/WEB 45m，CRYPTO/REVERSE 75m，PWN 90m |
| 最大尝试 | 3 次/题 |
| 冷池重试 | 90 分钟后 |
| 并发 | 5 个 solver，预留 1 槽 |
| 提交 | 练习场默认 solver 自己提交；正式赛关闭 solver_submit，改为主 agent + Verifier |

## 5. 调度循环

主 agent 每 10 分钟被唤醒一次（放题窗口缩到 5 分钟），执行：

```
poll → select --all → ingest --all-new → monitor → cycle
  → dispatch / replace / verify / submit / utility
```

- `cycle.py` 只生成计划，不执行；执行由主 agent 用 `attempt.py` / Agent 工具完成。
- 子 agent 用 `run_in_background: true` 启动；启动后立刻 `attempt.py bind` 记下 agent id。
- **不要在同一轮里等待子 agent**；它有 45~90 分钟预算，会跨多轮。
- **HANDOFF ≠ agent 已停止**：有 `agent_id` 时先 `SendMessage` 问状态或等完成通知，确认停止后再 close。`filejava` a3 写了 HANDOFF 后继续跑并最终解出，提前 close 会丢掉结果。
- 新题优先占用预留槽；队列空时才派 Utility（工具链检查、复现、writeup、第二视角）。

### 子 agent 受限提交（solver_submit）

练习场可让子 agent 自己提交，拿平台判定作为即时 oracle；正式比赛建议关闭，避免错误提交被罚。

```bash
# 子 agent 只能交自己 attempt 的 flag；必须有 solution.md；默认每 attempt 最多 3 次
python scripts/submit.py --attempt-dir problems/<fid>/attempts/aN --solver
```

- 开关：`workspaces/<platform>/config.yaml -> submission.solver_submit`
- 上限：`submission.solver_max_submissions`（默认 3）
- accepted=true 时脚本自动：state → `SOLVED`、attempt → `solved`、写 `ACCEPTED.md`
- accepted=false 时返回退出码 2，并打印剩余次数；solver 只能按错误修正，禁止盲试
- 主 agent 看到 `SOLVED` 后不再重复提交；只检查 `ACCEPTED.md` / `writeup.md`
- 正式比赛：`solver_submit: false` 或 `solver_requires_verifier: true`

### 选题/调度策略（A/B 实测结论）

- **选题**：`selection.strategy: portfolio`，配额按比例（默认 5 高 / 3 中 / 2 低）用于排序；题目范围是当前所有可见未解题目。
- **调度**：`priority.mode: hybrid` —— 先吃完 high 桶（高解出/简单题），再按 50/30/20 配额吃中低档。
- **A/B 结果**（3 对，CRYPTO/REVERSE/MISC）：easy-first 总耗时约 0.46x、token 约 0.33x；portfolio 中档 3/3 也解出，但单题成本高 2–5x。
- **结论**：portfolio 不是提速方案，是覆盖/难题价值方案；等分制先用 easy/hybrid，动态计分或高难题分值高时才把中低档提前。
- 离线回测脚本已移除；以上为当时 A/B 实测结论，保留作策略依据。
- 手动切换：`cycle.py --mode hybrid|portfolio|practice|competition`；`select.py --all --strategy portfolio|stratified|random|easy --dry-run`。

## 6. 48 小时运行

1. 确认机器不休眠、ZCode 不退出、网络稳定；token 有效期覆盖比赛时长。
2. 用 `CronCreate` 建周期任务，prompt 示例：
   > 读取本项目的 `RUNBOOK.md` 和 `prompts/main.md`，执行一轮调度：poll → select --all → ingest --all-new → monitor → cycle，按 actions 派活/替换/验证/提交，然后结束。不要等待子 agent。
3. 每隔 60 分钟写一次检查点：`state.json` 摘要 + 已解列表 + 当前槽位 → `logs/checkpoint-<时间>.md`。
4. 每 6 小时检查 token、磁盘、失败率；异常时降并发。

时间表：

| 阶段 | 重点 |
|---|---|
| T-24h~T0 | 演练、装工具、验证提交链路、准备 Utility 任务池 |
| T0~T1h | 首批题入库+分诊+铺满 solver（留 1 槽） |
| T1~12h | 高频轮转；25 分钟停滞即换人换思路 |
| T12~24h | 冷池第二波；结合提示/他队解出情况复活冻结题 |
| T24~40h | 深水区；Utility 转向复现、writeup、辅助停滞题 |
| T40~48h | 只做低风险动作：验证、补交、报告；不开大工程 |

## 7. 崩溃恢复

重启后：

1. `python scripts/monitor.py` 看所有 attempt 的心跳。
2. `state.json` 里 `status=running` 的 attempt：
   - 心跳新鲜 → 用 `SendMessage` 联系原 agent id（若有）继续；
   - 心跳过期 → `attempt.py close --status stalled`，再 `start` 新 attempt（先读 HANDOFF）。
3. `VERIFYING` 且有 `candidate_flag.txt` → 补派 Verifier，再提交。
4. 提交前查 `state/submissions.jsonl`，避免重复。
5. `state/.lock` 若残留且超过 20 分钟，脚本会自动清理；确认没有第二个调度器在跑。

## 8. Token 维护

- 位置：`workspaces/<platform>/secrets/token.txt`（每场一个 workspace），只写 JWT 本身，不带 `Bearer `。
- 更新：从浏览器 DevTools 复制新的 `authorization` 头，去掉前缀写入即可。
- 不要放进 prompt、日志、截图、git；比赛结束建议重置。
- 401 时所有脚本会明确报错，主 agent 应停止派活并通知人工。

## 9. 安全与合规

- 只做 CTF 授权范围内的事：题目附件里的目标、题目给出的 URL/靶机。
- 禁止扫描平台、其他队伍、公网主机；禁止破坏性命令。
- 下载附件不发 token 给 CDN；提交只走官方接口。
- 子 agent 只写自己的 attempt 目录；主 agent 不读大附件。
- 平台轮询保持礼貌：全量 10 分钟一次，页间 150ms；429 立即退避。

## 10. 题解与 OSINT 政策

默认**禁止**以下行为（正式比赛通常视为违规，可能被取消资格）：

- 搜索题目名称、公开 writeup、题解博客、视频
- 下载官方 `solution/`、CTF 源码仓库、flag 仓库或镜像
- 用外部答案替代本地附件/靶机分析

允许：通用工具文档、语法查询、自己写脚本。

执行规则：

- Solver prompt 已写入禁令；Verifier 如发现候选来自外部答案，必须 `reject`。
- 主 agent 收到含 "writeup / 官方题解 / 源码仓库 / 搜索到 flag" 的报告，**不得提交**；关闭 attempt 并冻结题目。
- 违规样例：某题使用了官方题解仓库，结果已作废并 `FROZEN`，见该 attempt 的 `REJECTED.md`。
- 练习场如确需放开：修改 `workspaces/<platform>/config.yaml` 的 `research.allow_public_writeups` / `allow_official_solutions`，并重新派 attempt；正式比赛请保持 `false`。

## 11. 故障排查

| 现象 | 处理 |
|---|---|
| `401 未授权` | 更新对应 `workspaces/<platform>/secrets/token.txt` |
| `429 限流` | 本轮停止拉题，下轮再试；`poll/ingest` 退出码 3；`submit` 429 不计次数；调大 `full_scan_minutes` |
| `token 文件为空` | 检查文件是否只有一行 JWT |
| 附件 md5 不匹配 | 重新 `ingest.py --force`；仍失败则标记人工 |
| zip 解压为空/加密 | `password` 可能在描述里；让 solver 处理，不要硬解 |
| `状态锁被占用` | 确认没有第二个主循环；等 20 分钟或手动删 `.lock` |
| 子 agent 无心跳 | `monitor` 判 stalled → 关闭并换人；不要等它自然结束 |
| 提交 accepted=false | 记录拒绝原因，回冷池；禁止原样重复提交 |
| 端口/靶机不可达 | 检查题目描述是否要求内网/VPN；写 blocked 并通知人工 |

## 12. 容器/靶机配额策略

容器题有两个独立资源池，不能只按 solver 槽位算：

- **solver 槽**：`limits.max_solvers`（默认 5）
- **容器槽**：平台允许的同时活跃靶机数；`targets.max_active`（0 = 用平台 limit）+ `targets.reserve`（默认 1）

准入规则：

1. `cycle.py` 每轮调用 `adapter.target_quota(state)` 获取 active/limit/reserve/free；有容器 API 的平台在自身 adapter 里实现 target 方法。
2. 容器题只有在 `free > 0` 时才生成 dispatch；否则进入 `deferred_target`，本轮不派 solver，非容器题继续填槽。
3. `attempt.py start` 的 `target.py ensure` 会再次做配额检查；配额满时直接报错，不创建靶机、不启动 solver。
4. 同一题的所有 attempt 复用同一靶机实例，不按 attempt 重建；重建会改变动态 flag。
5. SOLVED/FROZEN/过期的靶机用 `target.py cleanup` 销毁，释放容器槽。
6. 靶机到期前 `renew-target` 续期；动态 flag 题目读到 flag 后立即提交，验证期间不得重启。

命令：

```bash
python workspaces/<platform>/target.py quota      # active/limit/reserve/free
python workspaces/<platform>/target.py status     # 容器题 + 配额
python workspaces/<platform>/target.py cleanup    # 销毁已解/冻结/过期靶机
```

固定上限示例（平台只允许 3 个容器）：`max_active: 3`、`reserve: 1` → 最多 2 个容器题并行，剩余 solver 槽派非容器题。只有 2 个容器槽时，第 3 道容器题会 deferred，不会把 solver 卡死在开靶机上。

没有容器 API 的平台由 `adapter.target_quota()` 返回 unsupported，本节不适用。

## 13. 已知限制

- 本工具面向 **ZCode 会话内**运行；宿主机/客户端退出后 Cron 唤醒也不会执行。48h 需要常驻机器。
- 子 agent 无法被强制中断在某个工具调用中；"替换"= 关闭旧 attempt + 开新 attempt，旧 agent 可能还会跑一会儿，属正常。
- 自动解压只处理 zip/tar；7z/rar/加密包留给 solver。
- 题目数量/发布方式由平台决定；`poll.py` 用 ID diff 检测新题；正式比赛把 `priority.mode` 改为 `competition`。
- 提交以 adapter 的 `is_solved`/平台响应为准；`poll.py` 会把平台 `is_solved=true` 自动同步到 state。详情接口滞后时，用 `submit.py --challenge <fid> --recheck` 手动回查。
- **部分容器题的 flag 按实例动态生成**：重启/重建靶机会得到新 flag。读到后立即提交，Verifier 不得重启靶机；具体见平台 workspace README。
