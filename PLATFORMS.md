# 接入其他比赛

## 0. 新平台接入流程

默认假设：**全新未知平台**。项目只提供 `templates/workspace/` 一个通用模板；没有自动探测或 profile 生成脚本。

### 0.1 建 workspace

```bash
python scripts/new_workspace.py --name <platform> --base-url https://<platform>
```

放好 `secrets/`，编辑 `config.yaml`，设置 `CTF_CONFIG`。

### 0.2 写 adapter.py

从用户给的 curl/HAR、浏览器 DevTools 或 API 文档里确认四件事：

- 列表：路径、分页字段、题目 id/name/category/points/solve_count
- 详情：description/files/solved/has_container
- 提交：method、body 字段、accepted 判定
- 附件：URL 是否需要 cookie/token，是否签名 URL

然后实现 `workspaces/<platform>/adapter.py` 的 `Adapter`（继承 `adapter_base.BaseAdapter`）。

### 0.3 只有 curl/HAR 时

不要重放 curl 里的 POST；只提取：

- URL → `base_url` + submit 路径
- method/headers/body → `submit_request`
- cookie/CSRF/token → 写入 workspace 的 `secrets/`
- challenge id/flag 字段名 → 提交 body 模板

列表和详情用浏览器 DevTools 的只读请求补全。提交语义（accepted 字段、附件下载）必须用真实 flag 验证。

### 0.4 验收顺序

```bash
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/poll.py --json
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/ingest.py --challenge <fid>
CTF_CONFIG=workspaces/<platform>/config.yaml python scripts/submit.py --challenge <fid> --dry-run
```

- `poll.py` 报 `NotImplementedError`：`list_challenges` 未实现或返回值不符合分页契约
- `ingest.py` 失败：`challenge_detail` 或 `download_session` 有问题
- `submit.py --dry-run` 只展示请求模板，不提交
- 用一道已解出的题做一次真实提交，确认 `accepted` 判定后，才开 `solver_submit`

当前内置：

| 平台类型 | 入口 | 说明 |
|---|---|---|
| generic | `templates/workspace/` | 唯一模板：Adapter 骨架 + config + README |

切换平台用环境变量，不改代码：

```bash
python scripts/new_workspace.py --name myctf --base-url https://<platform>
export CTF_CONFIG=workspaces/myctf/config.yaml
python scripts/poll.py
python scripts/select.py --all
python scripts/ingest.py
python scripts/cycle.py --mode hybrid
python scripts/submit.py --challenge <fid> --dry-run
```

PolarCTF 细节（单页返回、文件签名 URL、提交字段）在接入时写进该 workspace README。

其他比赛按下面两条路线处理。

## 路线 A：同一平台，换比赛

- **DASCTF**：建 generic workspace，在 adapter.py 实现 practice/stage API。
- **其他平台**：复制/新建对应 workspace，改 `workspaces/<platform>/config.yaml` 和 `adapter.py`；`scripts/` 不改。
- 换赛事后清空该 workspace 的 `state/`、`raw/`、`problems/`，避免旧题混入。

## 路线 B：接一个新平台（推荐 adapter）

CTF 平台差异集中在 6 个动作上。把差异关进 adapter，编排层（select/cycle/attempt/monitor）不用动。

### B1. 统一 Challenge 结构

```json
{
  "id": "平台唯一 id",
  "friendly_id": "平台展示 id（可空）",
  "name": "题目名",
  "category": "WEB/PWN/...",
  "difficulty": "Easy/Medium/Hard/未知",
  "points": 500,
  "solve_count": 12,
  "is_solved": false,
  "has_container": false,
  "description": "题面 markdown/文本",
  "files": [
    {"file_name": "a.zip", "download_url": "https://...", "file_size": 123, "file_md5": "..."}
  ],
  "connection_info": "nc host port / http://...",
  "hints": [],
  "raw": {}
}
```

### B2. Adapter 必须实现的接口

| 方法 | 作用 |
|---|---|
| `list_challenges(page=1, page_size=None, **filters)` | 返回 `{"data":[...], "pagination":{"current","page_size","total"}}`；`id` 必须稳定 |
| `challenge_detail(cid)` | 题面/附件/连接信息/是否已解/是否有容器 |
| `download_session()` | 返回 requests.Session；附件下载鉴权在这里处理，token 不要发给第三方 CDN |
| `submit_request(cid, flag)` | 构造 dry-run 请求：`{"url","method","body","flag_key"}` |
| `submit_flag(cid, flag)` | 真实提交：`{"http_status","payload","accepted","message"}` |
| `is_solved(cid)` | 单题是否已解；列表接口通常比详情可靠 |
| `ensure_target` / `target_quota` / `cleanup_targets`（可选） | 容器创建/配额/销毁 |

### B3. 新平台要写什么

- `workspaces/<platform>/adapter.py`：实现 `Adapter` 类（继承 `adapter_base.BaseAdapter`），这是**唯一代码**
- `workspaces/<platform>/config.yaml`：base_url/认证文件/策略
- 可选 `workspaces/<platform>/target.py`：有容器题时再写
- `scripts/` 全部不改；`select/cycle/attempt/monitor` 吃统一 state

### B4. 配置模板

平台代码放在 `workspaces/<platform>/adapter.py`，实现 `Adapter` 类（继承 `adapter_base.BaseAdapter`）。

```yaml
workspace: "workspaces/<platform>"   # state/raw/problems/logs/secrets 都放这里
platform:
  adapter: "generic"
  base_url: "https://ctf.example.com"
  cookie_file: "secrets/cookies.txt"
  csrf_file: "secrets/csrf.txt"
  token_file: "secrets/token.txt"
  page_size: 100
  competition_id: "<id>"       # 可选，部分平台用 practice_id

selection: {strategy: portfolio, quotas: {high: 5, mid: 3, low: 2, verylow: 0}}
priority: {mode: hybrid}
targets: {max_active: 0, reserve: 1}
submission:
  solver_submit: true          # 练习场；正式比赛改 false
  auto_submit: false
  require_verifier: true
research:
  allow_public_writeups: false
```

### B5. CTFd 常见映射

以 CTFd v3 为例（不同实例可能禁用 API 或改鉴权，先实测）：

| 动作 | 请求 |
|---|---|
| 列表 | `GET /api/v1/challenges?page=1&per_page=100` |
| 详情 | `GET /api/v1/challenges/{id}` |
| 附件 | 详情里的 `files`，或 `/files/{file_id}/{filename}` |
| 提交 | `POST /api/v1/challenges/attempt`，body `{"challenge_id": id, "submission": "flag{...}"}` |
| 已解 | 列表项 `solved_by_me`，或提交响应 `status=correct/already_solved` |
| 鉴权 | `Authorization: Token <token>`；有的实例用 session + CSRF |

提交响应通常是：

```json
{"success": true, "data": {"status": "correct", "message": "Correct"}}
```

## 路线 C：游戏客户端型比赛

不要套附件/网页提交流程。需要：
- 门户监控（挑战卡片/令牌/排行榜）需单独实现；
- 开赛 reveal team token；
- 游戏客户端获取/安装/逆向/自动化；
- 游戏内成就或 flag 提交。

## 路线 D：平台只提供 MCP

如果平台没有 REST/curl，只给了 MCP server：

- 不要改 `poll/select/ingest/cycle/attempt/submit`；
- 只实现 `workspaces/<platform>/adapter.py`，内部用 `scripts/mcp_client.py` 调平台 MCP；
- 配置 `platform.mcp`：`transport`、`url` 或 `stdio command`、`headers_file/env_file`、`tool_map`；
- MCP tool 返回 text/structuredContent/resource，adapter 负责归一化成 BaseAdapter 契约；
- 没有分页就返回 `pagination={current:1,page_size:len(items),total:len(items)}`；
- 平台 MCP 只给文件 resource/blob 时，实现可选 `adapter.download_file()`，`ingest.py` 会优先调用；
- 没有 submit 工具就明确 `NotImplementedError`，不要伪造 accepted。

示例：

```yaml
platform:
  adapter: "mcp"
  base_url: "mcp://platform"
  mcp:
    transport: "streamable-http"
    url: "https://platform.example/mcp"
    headers_file: "secrets/mcp_headers.json"
    timeout: 30
    tool_map:
      list_challenges: "list_challenges"
      challenge_detail: "get_challenge"
      submit_flag: "submit_flag"
      is_solved: "check_solved"
```

项目自己的 `mcp/server.py` 和平台 MCP 是相反方向：前者是项目对外暴露，后者是平台 adapter 向上游调用。

## 接入测试顺序

1. 只读：列表、详情、附件下载、session/team id；
2. 入库：`ingest.py`，确认附件 hash/解压；
3. 提交 dry-run：`submit.py --dry-run`；
4. 用真实解出的 flag 做第一次提交，记录 HTTP 状态/响应字段；
5. 确认 `accepted` 判定与平台一致后，再开 solver_submit。

**禁止**用盲猜 flag 反复试提交；正式比赛可能限制次数或判违规。

## 正式比赛开关

```yaml
submission:
  solver_submit: false
  auto_submit: false
  require_verifier: true
research:
  allow_public_writeups: false
  allow_official_solutions: false
targets:
  max_active: 3        # 按平台固定上限填；0=用平台 limit
  reserve: 1
poll:
  full_scan_minutes: 5
```

另外：赛前确认 token/cookie 有效期覆盖比赛时长；宿主机不休眠；轮询尊重 429；容器题动态 flag 读到后立即提交，验证器不得重启靶机。
