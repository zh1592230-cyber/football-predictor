# Football Predictor v0.9.8

赛前足球分析工具。当前版本用 Dixon–Coles 得分矩阵、Elo、市场融合和常见比分先验，输出 1X2 与比分概率。仓库同时保留 v0.9.41 的赛程适配器、结算和参数扫描，供已有脚本和测试继续使用。

这是研究与赛前复盘软件。报告记录概率和回测命中。

## v0.9.8 模型

生产参数：`configs/MODEL_settings_v0.9.8.json`。历史参数在 `configs/model_history/`。

相对 v0.9.7 的主要参数变化：

| 参数 | v0.9.7 | v0.9.8 |
| --- | --- | --- |
| `common_score_strength` | 0.22 | 0.27 |
| `extreme_total_decay.domestic.6` | 0.58 | 0.62 |

同一份设置还把 `score_refinement.low_score_boost` 调到 1.12、`high_score_decay` 调到 0.85，并增加 `stakes=weakened`。核心引擎是 `src/predict.py`，流水线 `src/pipeline.py` 使用这份 v0.9.8 设置。

## 环境变量

密钥只从环境变量或 GitHub Actions secrets 读取。不要把密钥写进 `config/config.yaml`、`.env` 以外的文件，或提交记录。`.env.example` 只列出名称。

| 变量 | 用途 |
| --- | --- |
| `THE_ODDS_API_KEY` | The Odds API，实时赔率。实时流水线必填 |
| `FOOTBALL_DATA_API_KEY` | football-data.org，请求头 `X-Auth-Token`。实时流水线必填 |
| `TELEGRAM_BOT_TOKEN` | 预留。当前构建不发送远程消息 |
| `TELEGRAM_CHAT_ID` | 预留 |
| `FEISHU_WEBHOOK_URL` | 预留 |
| `FOOTBALL_SCHEDULE_URL` | 仅 v0.9.41 适配器 `scripts/run_today.py` |
| `FOOTBALL_ODDS_URL` | 仅 v0.9.41 适配器，可选 |
| `FOOTBALL_API_TOKEN` | 仅 v0.9.41 适配器的 Authorization 头，可选 |
| `FOOTBALL_DATA_ROOT` | 测试或隔离运行时改写 `data/` 位置 |

`config/config.yaml` 里的 `api.*.key` 会被忽略。

## 本地运行

Python 3.10+，运行时只用标准库。

```bash
pip install -r requirements.txt
cp .env.example .env
# 在 .env 中填写 THE_ODDS_API_KEY 与 FOOTBALL_DATA_API_KEY

python -m src.pipeline
python -m src.pipeline --date 2026-12-06
python -m src.pipeline --date 2026-12-06 --offline
python -m src.backtest.runner --sync --date 2026-12-06
python -m src.backtest.runner --sync-recent
python -m src.backtest.runner --weekly

./run_daily.sh
./run_daily.sh 2026-12-06 --offline
```

`--offline` 只读取 `data/raw/<date>/fixtures.json` 和 `odds.json`，不访问外部 API。仓库里带有 2026-12-01 至 2026-12-06 的原始快照和当时的报告。缺少任一实时采集密钥时，`./run_daily.sh` 跳过现场采集，仍会把已有赛果写入结果库并刷新回测，退出码为 0。

伤停覆盖文件：`data/raw/<date>/injury_override_<Home>_vs_<Away>.json`。手工赛果：`data/raw/<date>/results_override.json`，由结果采集写入 `data/results/<date>.json`。

## 赛果与回测

终场比分只从 `data/results/YYYY-MM-DD.json` 进入回测。采集步骤会：

1. 读入手工 `results_override.json`（延期、取消、没有比分的记录会留下，但不算终场样本）。
2. 若环境里有 `FOOTBALL_DATA_API_KEY`，再请求 football-data.org 的 `FINISHED` 比赛。官方终场比分优先于手工记录。没有这个变量时不发请求，已保存的比分保留。
3. 用同一份结果库重算 `data/reports/backtest_YYYY-MM-DD.json`，并按 ISO 周重写 `weekly_summary_YYYY-Www.md`。

因此日回测和周回测的场次数、命中数一致。2026-12-01 至 2026-12-06 属于 ISO 周 `2026-W49`。早先用 `%W` 写成的 `weekly_summary_2026-W48.md` 停在 12 月 4 日的部分样本上，不能当作这几天的汇总。

v0.9.41 的 `scripts/run_backtest.py` 仍结算调用方提供的预测文件和结果文件。结果库里带 `match_id` 的终场记录可以经 `to_settlement_results()` 转成它要的 `match_id` / `home_goals` / `away_goals`。

## v0.9.41 适配器

`scripts/run_today.py`、`scripts/run_backtest.py`、`scripts/run_backtest_report.py` 和 `scripts/scan_params.py` 仍对应 `configs/params_v0941.json` 与 `src/model/`。未设置 `FOOTBALL_SCHEDULE_URL` 时，今日入口会报配置错误，不会把样例伪装成当日赛程。`FOOTBALL_PREDICTOR_DEMO=1` 只读取本地 `data/samples/`，样例结果标记为 `demo`。

```bash
python scripts/run_today.py --date 2026-11-08
python scripts/run_today.py --test-schedule
python -m unittest discover -s tests -v
```

Dixon–Coles 在 v0.9.41 模块中的符号约定不变：`tau00=1-lambda_home*lambda_away*rho`、`tau01=1+lambda_home*rho`、`tau10=1+lambda_away*rho`、`tau11=1-rho`。标记为 `live` 的比赛会跳过。

## 自动化

定时与手动步骤见 [AUTOMATION.md](AUTOMATION.md)。GitHub Actions 的 `daily-jingcai` 先调用 `python -m src.pipeline`，再调用 `python -m src.backtest.runner`，与 `./run_daily.sh` 的顺序一致。定时触发在 `THE_ODDS_API_KEY` 或 `FOOTBALL_DATA_API_KEY` 缺失时跳过采集并成功结束；赛果刷新仍会执行。手动运行可以选择 offline，或在密钥缺失且未选 offline 时失败。

分析作业若写出了新的 `report_<date>`，同一次运行的赛果作业会先拿到这些报告再回测。随后有实质变化的 `data/results/`、赛前报告、`backtest_*.json` 和 `weekly_summary_*.md` 会提交回当前分支，下一次定时任务才能读到它们。仅有生成时间变化时不提交。日志、原始采集文件和 `.env` 不会进入这次提交。
