# 自动化任务说明（football-predictor v0.9.8）

仓库：https://github.com/zh1592230-cyber/football-predictor

## 1. GitHub Actions

工作流：`.github/workflows/daily_jingcai.yml`  
测试：`.github/workflows/tests.yml`（push / pull request，不使用密钥，不定时）

- **定时**：每天 UTC 00:00，约北京时间 08:00
- **手动**：Actions → daily-jingcai → Run workflow

定时任务有两段，和本地 `./run_daily.sh` 一样先分析、再刷新赛果。`results` 等 `analyze` 结束，不再各用一份互不相干的 checkout。

```bash
python -m src.pipeline --date <北京时间当天>
python -m src.backtest.runner --sync-recent
python -m src.persist commit --push-ref <当前分支>
```

第一段在 `THE_ODDS_API_KEY` 或 `FOOTBALL_DATA_API_KEY` 缺失时跳过现场采集并成功结束。第二段只在要访问 football-data.org 时需要 `FOOTBALL_DATA_API_KEY`；变量未设置时不发请求，仍把手工赛果写入 `data/results/` 并重算日回测和 ISO 周回测，退出码为 0。第三段把有实质变化的产出提交回当前分支。

手动勾选 offline 时，采集追加 `--offline`，赛果同步追加 `--no-network`。填写日期时，赛果同步改为 `--sync --date <该日>`。

### 产出如何留下来

Runner 关机后，只存在于该次作业磁盘上的文件会消失。只上传 artifact 也不能给下一天用：下一次定时任务是新的 checkout，读的是 git 里的文件。

同一次运行：

1. `analyze` 在没有跳过且流水线成功时，把 `report_<date>.json`、`report_<date>.md`、`push_<date>.txt` 上传为 artifact `jingcai-reports-<date>`。
2. `results` 下载这份 artifact 到 `data/reports/`，再跑赛果同步。因此同一天新写出的报告能进入当次回测。
3. `python -m src.persist commit` 在内容有变化时提交并 `git push` 到当前分支。这是普通推送，不会 `--force`。

提交范围只有：

| 路径 | 内容 |
| --- | --- |
| `data/results/YYYY-MM-DD.json` | 终场比分库 |
| `data/reports/report_YYYY-MM-DD.json` | 赛前报告 |
| `data/reports/report_YYYY-MM-DD.md` | 赛前报告 |
| `data/reports/push_YYYY-MM-DD.txt` | 本地报告副本 |
| `data/reports/backtest_YYYY-MM-DD.json` | 日回测 |
| `data/reports/weekly_summary_YYYY-Www.md` | ISO 周回测 |

不提交 `data/logs/`、`data/raw/`、`.env` 或其他路径。若这些允许提交的文件里出现 `THE_ODDS_API_KEY` 或 `FOOTBALL_DATA_API_KEY` 的赋值，提交会中止，日志里只有密钥名称，没有值。`generated_at`、`updated_at` 和「生成时间」单独变化不算实质变化，不会多一次提交。

定时 analyze 因密钥缺失跳过时，没有新报告可交接。`results` 仍会合并已在仓库里的 `results_override.json`，在 `FOOTBALL_DATA_API_KEY` 未设置时不访问 football-data.org，重算回测，并把有变化的结果、日回测和周回测推回仓库。下一次运行 checkout 到的就是这些文件，而不是只停留在最初随仓库附带的 2026-12-01 至 2026-12-06 快照。

Artifact `jingcai-results-<date>` 仍可下载，方便看这一次的文件。下一天的输入是 git 提交。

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

- **schedule**，且 `THE_ODDS_API_KEY` 或 `FOOTBALL_DATA_API_KEY` 为空：打印跳过说明，exit 0，不调用采集接口。`results` 仍刷新赛果和回测，并在内容有变化时提交回当前分支。
- **workflow_dispatch**，勾选 offline：运行 `python -m src.pipeline --offline`。
- **workflow_dispatch**，未勾选 offline 且密钥齐全：实时采集并使用 v0.9.8 模型。
- **workflow_dispatch**，未勾选 offline 且密钥缺失：exit 1，便于手动排查。`results` 仍会跑完并保存有变化的赛果刷新。

### 配置后验证

1. Actions → **daily-jingcai** → **Run workflow**
2. 尚未配置密钥时勾选 **offline**，并填写已有快照的日期，例如 `2026-12-06`
3. 成功后查看 Summary。同一次运行的报告在 artifact `jingcai-reports-YYYY-MM-DD`，赛果和回测在 `jingcai-results-YYYY-MM-DD`。有实质变化时，这些文件也会出现在该分支的新提交里。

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

## 3. 赛果闭环

结果库：`data/results/YYYY-MM-DD.json`。

```bash
python -m src.backtest.runner --sync --date 2026-12-06
python -m src.backtest.runner --sync-recent
python -m src.backtest.runner --sync-recent --no-network
python -m src.backtest.runner --weekly
python -m src.backtest.runner --week 2026-W49
```

`--sync` 先合并 `data/raw/<date>/results_override.json`，再在 `FOOTBALL_DATA_API_KEY` 已设置时拉取 football-data.org 的终场比分，最后写回测。`--weekly` 不访问网络，只按 ISO 周把结果库和 `report_*.json` 汇总成 `weekly_summary_YYYY-Www.md`。周文件里的命中数等于该周各日 `backtest_*.json` 的合计。

2026-12-07 前后的两份周报对不上，是因为它们不是同一条计算：

- `backtest_2026-12-06.json` 当时把已有比分的场次都算进样本，包括延期且没有比分的一场，所以样本数比后来的周报叙事多 1。
- `weekly_summary_2026-W48.md` 由旧的 `%W` 周编号在 2026-12-04 生成，只含 12 月 1–2 日（n=9）。12 月 5–6 日的回测文件已经存在，但这份周报没有再读它们。
- 手写的 `weekly_summary_2026-W49.md` 用 ISO 周覆盖 12 月 1–6 日，和 `%W` 的 W49（从 12 月 7 日开始）不是同一周。

现在周编号固定为 ISO。12 月 1–6 日写入 `weekly_summary_2026-W49.md`。延期和无比分记录不进入终场样本。

## 4. 其他入口

```bash
python -m src.pipeline --date 2026-12-06
python -m src.pipeline --date 2026-12-06 --offline
python -m unittest discover -s tests -v
```

v0.9.41 赛程检查仍是 `python scripts/run_today.py --test-schedule`，它依赖 `FOOTBALL_SCHEDULE_URL`，不属于每日工作流。`scripts/run_backtest.py` 仍结算调用方给出的预测文件和结果文件。
