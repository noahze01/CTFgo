# {{PLATFORM_NAME}} workspace

这是由 `scripts/new_workspace.py` 生成的一次性平台工作目录，不属于项目代码。

- `config.yaml`：平台配置（base_url/auth/策略）
- `adapter.py`：平台 Adapter（唯一需要写的平台代码）
- `secrets/`：cookie/CSRF/token（勿外传）
- 运行后自动生成：`state/ raw/ problems/ logs/`

## 接入顺序

1. 把 cookie/CSRF/token 放进 `secrets/`
2. 编辑 `config.yaml` 的 `base_url`、认证文件、`prompts.flag_hint`
3. 补全 `adapter.py` 的：
   - `list_challenges`
   - `challenge_detail`
   - `submit_request` / `submit_flag`
   - 可选 `supports_targets` / `ensure_target` / `target_quota`
4. 跑：

```bash
CTF_CONFIG=workspaces/{{PLATFORM_NAME}}/config.yaml python scripts/poll.py
CTF_CONFIG=workspaces/{{PLATFORM_NAME}}/config.yaml python scripts/select.py --all
CTF_CONFIG=workspaces/{{PLATFORM_NAME}}/config.yaml python scripts/ingest.py
```

`poll.py` 能跑通就说明 `list_challenges` 已接好；报 `NotImplementedError` 表示 adapter 还没补完。

## 约束

- 不把平台代码写回 `scripts/`。
- 不用盲猜 flag 提交；先 dry-run，再用真实 flag 验证 `accepted`。
- cookie/token 失效时停止派活并报告。
