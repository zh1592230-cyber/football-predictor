# 自动化任务说明（football-predictor v0.9.8）

仓库：https://github.com/zh1592230-cyber/football-predictor

## 1. GitHub Actions

工作流：`.github/workflows/daily_jingcai.yml`  
测试：`.github/workflows/tests.yml`（push / pull request，不使用密钥，不定时）

- **定时**：每天 UTC 00:00，约北京时间 08:00
- **手动**：Actions → daily-jingcai → Run workflow

定时任务调用：

```bash
python -m src.pipeline --date <北京时间当天>
```

手动勾选 offline 时追加 `--offline`，只读取 `data/raw/<date>/` 里已经保存的赛程和赔率。

### 必配 Secret

只在仓库 Settings → Secrets and variables → Actions 中配置名称，不要把值写进仓库。

| Name | 说明 |
| --- | --- |
| `THE_ODDS_API_KEY` | The Odds API |
| `FOOTBALL_DATA_API_KEY` | football-data.org，作为 `X-Auth-Token` |

可选、当前构建不会真正外发：

| Name | 说明 |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | 预留 |
| `TELEGRAM_CHAT_ID` | 预留 |
| `FEISHU_WEBHOOK_URL` | 预留 |

v0.9.41 适配器仍认识 `FOOTBALL_SCHEDULE_URL`、`FOOTBALL_ODDS_URL`、`FOOTBALL_API_TOKEN`。每日工作流不再读取它们。

### 定时任务为什么曾经每天失败

`daily-jingcai` 从 2026-11-09 到 2026-12-06 共 28 次定时运行，结论全部是 failure，没有成功记录。最近一次（2026-12-06，run `47614835707`）在 “Run daily prediction” 约 1 秒内退出，日志为：

`FOOTBALL_SCHEDULE_URL` 为空，`FOOTBALL_PREDICTOR_DEMO` 为空，然后 `::error::` 且 exit 1。

demo 只在 `workflow_dispatch` 的输入里赋值，cron 到不了那个分支。密钥一直没配，所以每个定时跑都会失败并触发失败通知。

现在的行为：

- **schedule**，且 `THE_ODDS_API_KEY` 或 `FOOTBALL_DATA_API_KEY` 为空：打印跳过说明，exit 0，不调用采集接口。
- **workflow_dispatch**，勾选 offline：运行 `python -m src.pipeline --offline`。
- **workflow_dispatch**，未勾选 offline 且密钥齐全：实时采集并使用 v0.9.8 模型。
- **workflow_dispatch**，未勾选 offline 且密钥缺失：exit 1，便于手动排查。

### 配置后验证

1. Actions → **daily-jingcai** → **Run workflow**
2. 尚未配置密钥时勾选 **offline**，并填写已有快照的日期，例如 `2026-12-06`
3. 成功后查看 Summary 与 artifact `jingcai-YYYY-MM-DD`

## 2. 本地 cron

```bash
chmod +x run_daily.sh
cp .env.example .env
# 在 .env 写入 THE_ODDS_API_KEY 与 FOOTBALL_DATA_API_KEY

./run_daily.sh
./run_daily.sh 2026-12-06
./run_daily.sh 2026-12-06 --offline

# crontab（北京 08:00）。密钥未设置时脚本退出码为 0。
# 0 8 * * * TZ=Asia/Shanghai /bin/bash -lc 'cd /path/to/football-predictor && ./run_daily.sh'
```

## 3. 入口

```bash
python -m src.pipeline --date 2026-12-06
python -m src.pipeline --date 2026-12-06 --offline
python -m src.backtest.runner --date 2026-12-02
python -m src.backtest.runner --weekly
python -m unittest discover -s tests -v
```

v0.9.41 赛程检查仍是 `python scripts/run_today.py --test-schedule`，它依赖 `FOOTBALL_SCHEDULE_URL`，不属于每日工作流。
