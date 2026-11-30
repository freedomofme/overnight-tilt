# Moomoo x Qoder 比赛方案

**结论:做"隔夜重仓、盘中轻仓"的纳指仓位,加一小篮超跌大盘股,由四个 agent 分工执行。** 每条规则都来自我们自己研究档案里通过验证的结果。

## 为什么是这个方案

- **收益只占 25%,而且是风险调整后的。** 回测里这个方案的夏普约 1.18,满杠杆是 0.84,一直持有是 0.91(2010–2026)。
- **隔夜效应是档案里最强的结果**(t=5.1)。实盘没采用是因为每年要成交约 500 次、成本太高;比赛每单只收 0.99 美元,这个障碍不存在。
- **不借钱、不做期权、不做空。** 1.3 倍隔夜敞口用 QQQ 加 TQQQ 实现,只占用约 6.9 万美元现金。
- **"测过 30 多个想法、大部分失败"本身就是策略与风控项的得分点。**

6 个交易日里结果主要是噪音:历史上同样长度的窗口,5% 分位是 −2.98%,95% 分位是 +3.66%。

## 文件

| 文件 | 用途 |
|---|---|
| [STRATEGY.md](STRATEGY.md) | 策略、证据、规则、风控、失效条件(英文,给评委和 Qoder 读) |
| [risk_limits.yaml](risk_limits.yaml) | 所有数字的唯一来源,agent 只读这里 |
| [agents/](agents/) | 协调员、研究员、风控审计、执行员四个 agent 的系统提示词 |
| [QODER_PROMPTS.md](QODER_PROMPTS.md) | 按顺序贴给 Qoder 的 9 段提示词(P0–P8) |
| [evidence/](evidence/) | 核心规则的回测脚本和输出 |

## 你要做的

1. 装好 Qoder Desktop,用它打开这个文件夹。
2. 装 moomoo OpenAPI 连接器、moomoo-skill、Qoder Cloud Agents 插件。
3. 按顺序贴 [QODER_PROMPTS.md](QODER_PROMPTS.md) 里的 P0 到 P4,每段后面有一条检查项,通过了再贴下一段。
4. P5(Slack)可选,P6(仪表盘)和 P7(每日复盘)在跑起来之后做,P8 在 11/28–11/30 生成提交材料。

## 时间

美东时间,括号里是新加坡时间。

| 日期 | 事项 |
|---|---|
| 11/19 周四 | 15:40(次日 04:40)第一次隔夜建仓,前提是 P0–P4 当天做完 |
| 11/20 周五 | 超跌个股最后入场日 |
| 11/26 周四 | 感恩节休市 |
| 11/27 周五 | 半日市,13:00(次日 02:00)收盘,按收盘价结算 |
| 11/30 周一 | 23:59 新加坡时间提交截止 |

## 现在怎么运行(2026-11-20 起)

每个周期由本机脚本 `tools/run_cycle.py` 依次调用云端的研究员、风控审计、执行员三个 agent,并在代码里复核它们给出的敞口和金额,不一致就不交易。云端协调员 agent 因为约一半的运行会卡死,已不在交易路径上。

定时由 macOS launchd 任务 `com.moomooqoder.cycle` 触发(新加坡时间 22:35 早间减仓、23:00–04:00 每小时风控检查、04:40 晚间建仓、05:15 日报)。

```bash
# 手动跑一轮(只研究和审计,不下单)
python3 tools/run_cycle.py evening_build --no-execute --ignore-clock
# 停止所有定时运行
launchctl bootout gui/$(id -u)/com.moomooqoder.cycle
# 恢复
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.moomooqoder.cycle.plist
```

每轮的完整记录在 `logs/cycles/`,摘要在 `logs/decision_log.jsonl`。状态页是 `dashboard/index.html`,每轮结束自动重建。

云端另有两个只读定时任务挂在风控审计 agent 上(它没有下单工具),作为不依赖本机的巡检:

| 名称 | ID | 时间(美东) |
|---|---|---|
| moomoo-cloud-risk-watch | `sched_297303dd8bf66fd820fdda6e` | 周一至周五 10:30–15:30 每小时 |
| moomoo-cloud-daily-report | `sched_d25f507e33213f90356db6fb` | 周一至周五 16:20 |

暂停:`python3 tools/qca.py schedule pause <ID>`。比赛结束后两个都要暂停。

## 三个要你知道的风险

- **比赛账户不能重置。**
- **净值跌到 92,000 美元(−8%)会自动清仓**,之后系统一直保持空仓。想提前人工停机,用上面的 `launchctl bootout` 命令。
- **风控是无状态的**:每次运行都从账户实时读取净值和持仓,不依赖云端保存的文件。

## 和 Qoder 的协作方式

指令和回报通过 `handoff/` 目录里的文件传递,见 [handoff/PROTOCOL.md](handoff/PROTOCOL.md)。
