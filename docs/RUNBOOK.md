# Forward 桌面客户端操作顺序

本次只开发和假 HTTP 测试，不执行以下联网命令。真人按 `handoff/HUMAN_STEPS.md` 准备 Forward Vault 和 `.env` 中的 `QODER_PAT`；不要把 token 放进命令行、聊天或 Git。

## 1. 验证 token → 创建或复用业务 Identity → 查 Vault

```sh
python3 tools/qca.py whoami
python3 tools/qca.py identity ensure --external-id moomoo-challenge-owner
python3 tools/qca.py vault list
```

`whoami` 是已认证的模板列表探针，不是用户身份查询。记录实际返回的 Identity/Vault ID；Vault/credential 的 `status: unknown` 不代表 OAuth 已验证。若 Vault 属于业务 Identity，另用 `vault list --identity <实际ID>` 查询该作用域。

## 2. 绑定三个子模板

把下面两个值替换为真实返回的 ID；不要照抄占位符。

```sh
IDENTITY_ID='实际返回的 idn_ ID'
VAULT_ID='实际 Forward Vault ID'
python3 tools/qca.py template attach-vault --vault "$VAULT_ID" --dry-run
python3 tools/qca.py template attach-vault --vault "$VAULT_ID"
```

只绑定 Researcher、Risk auditor、Executor，保留现有其他 Vault。Coordinator 永不绑定。干运行不联网，无法读取原映射的步骤会标为 deferred；实际执行先读完整映射再合并，不能拿单个新绑定覆盖其他绑定。绑定改变了子模板版本；在启动 Coordinator 前，由后续授权任务重新保存其原 roster 并读回，不能沿用旧版本记录。

## 3. 一次只读行情冒烟测试

另行获准后执行；不测试账户或订单，不修改环境网络设置。

```sh
python3 tools/qca.py session run --template tmpl_8f7fcb9f8a5dcb66f5ed39f4 --identity "$IDENTITY_ID" --message 'Call quote_stock_quote once for US.QQQ and report its timestamp. Call no other tools and delegate nothing.' --dry-run
python3 tools/qca.py session run --template tmpl_8f7fcb9f8a5dcb66f5ed39f4 --identity "$IDENTITY_ID" --message 'Call quote_stock_quote once for US.QQQ and report its timestamp. Call no other tools and delegate nothing.'
```

保留 session ID 和结果；超时不自动重发或取消，会话可能仍在运行。凭据失败不能当作网络策略阻断，更不能自动扩大 scope。冒烟测试不等于交易上线批准。

## 4. 定时计划：有截止时间的创建暂不可上线

官方创建页只承诺 `type/expression/timezone`，却在响应/错误说明出现 `start_at/stop_at`。客户端拒绝这两个未确认的请求字段，不会丢弃边界后创建无限期计划。以下完整比赛窗口请求应返回 `UNIMPLEMENTED`，不能去掉边界强行上线。

```sh
python3 tools/qca.py schedule create --identity "$IDENTITY_ID" --template tmpl_2fa348ebeaf9167fd2e125c4 --environment env_00vzie5x85jwh479vzqw --name moomoo-morning-reduce --message 'Run the morning_reduce cycle under the embedded limits.' --trigger-policy '{"type":"cron","expression":"35 9 * * 1-5","timezone":"America/New_York","start_at":"2026-11-19T00:00:00-05:00","stop_at":"2026-11-27T13:00:00-05:00"}' --dry-run
python3 tools/qca.py schedule list --identity "$IDENTITY_ID"
```

待平台澄清并补测边界语义、后续任务批准交易流程后再建正式计划。已知计划的操作方式如下；`pause` 不证明正在执行的批次已停止，`run-now` 会运行真实云任务，不能当作只读检查。

```sh
SCHEDULE_ID='本系统实际 schedule ID'
RUN_ID='实际 run ID'
python3 tools/qca.py schedule pause "$SCHEDULE_ID" --dry-run
python3 tools/qca.py schedule unpause "$SCHEDULE_ID" --dry-run
python3 tools/qca.py schedule run-now "$SCHEDULE_ID" --dry-run
python3 tools/qca.py runs get "$RUN_ID"
python3 tools/qca.py ledger pull --identity "$IDENTITY_ID" --schedule "$SCHEDULE_ID" --dry-run
```

确认选中的计划属于 Coordinator、该 Identity，且返回的 `execution.session_mode` 是 `new_session` 后，去掉 `ledger pull` 的干运行才会导入；复用/未知会话模式、会话出现多个用户轮次、缺失或损坏的决策块都拒绝导入。读取最后一个完整 `agent.message` 是客户端约定，真实多代理结果路由仍需验证；不猜测事件中未公开的模板字段。账本和状态只在桌面保存，不能充当云端审批或新交易授权。

创建命令也支持文档明确的 `once` 时间、固定日/时/分/秒的 `interval`（至少一分钟）和 `manual`；月份/年份等不明确的固定间隔语义及非数字 cron 表达式未实现。一次性时间是否晚于服务器当前时间由服务器判定，干运行不作此保证。
