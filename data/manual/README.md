# 手工导入

把核对过的赛程、赔率和伤停放到 `data/manual/<YYYY-MM-DD>/`。流水线不会编造缺了的字段。

`DATA_SOURCE=manual` 只读这一天的文件，不访问网络，并把它们当作当日竞彩名单。`DATA_SOURCE=auto` 先用密钥或竞彩网。`jingcai_only` 打开时，这里的记录只给已经在竞彩销售日上、还没有胜平负价格的场次补价格，不会加入销售日以外的比赛。用到的行会复制到 `data/raw/<日期>/manual_used.json`，之后可以用 `python -m src.pipeline --date <日期> --offline` 重放。

示例在 `data/manual/example/`，不会被当成某一天的数据。

## 每一行都要有的字段

| 字段 | 要求 |
| --- | --- |
| `source` | 网址或来源名称。不能空着，也不能写 unknown |
| `captured_at` | ISO-8601，必须带时区，例如 `2026-12-08T18:30:00+08:00` |

赔率还要有：

| 字段 | 要求 |
| --- | --- |
| `market` | 见下表 |
| `bookmaker` | 庄家或渠道名称，竞彩可以写 `竞彩` |

## market

| 填写 | 含义 |
| --- | --- |
| `jingcai_had` / `had` / `胜平负` | 竞彩胜平负。可以进入 1X2 概率 |
| `jingcai_hhad` / `hhad` / `让球胜平负` | 竞彩让球。只作记录，不代入胜平负 |
| `1x2` / `欧赔` / `h2h` | 国际胜平负。可以进入 1X2，报告会标明不是竞彩 SP |
| `asian_handicap` / `亚盘` | 亚盘。只作记录，不代入胜平负 |
| `totals` / `大小球` | 大小球。不代入胜平负 |

同一场同时有竞彩胜平负和国际胜平负时，概率用竞彩胜平负，另一条留在归档里。

## fixtures.csv

```csv
home,away,utc_date,competition,status,source,captured_at
Arsenal,Chelsea,2026-12-08T19:45:00Z,PL,TIMED,https://www.sporttery.cn/,2026-12-08T18:00:00+08:00
```

`fixtures.json` 用 `{"matches": [ ... ]}` 或直接一个列表。队名用 `home` / `away`。

## odds.csv

```csv
home,away,market,bookmaker,home_odds,draw_odds,away_odds,line,source,captured_at
Arsenal,Chelsea,jingcai_had,竞彩,1.85,3.40,4.20,,https://www.sporttery.cn/,2026-12-08T18:00:00+08:00
Arsenal,Chelsea,1x2,某欧洲庄,1.90,3.50,4.00,,https://example.com/odds,2026-12-08T18:05:00+08:00
```

价格要大于 1。三边不齐的胜平负不会算出概率，这场会进「数据不足，不输出概率」。

## injuries.json

```json
{
  "matches": [
    {
      "home": "Arsenal",
      "away": "Chelsea",
      "source": "https://example.com/team-news",
      "captured_at": "2026-12-08T17:00:00+08:00",
      "lambda_adjustment": {"home": -0.25, "away": 0.0},
      "note": "主队一名主力缺阵"
    }
  ]
}
```

`lambda_adjustment.home` / `away` 是加到 λ 上的数，不是新的 λ。缺 `source` 或 `captured_at` 的调整会被拒绝，日志写明原因，模型不采用。绝对值超过 `config/config.yaml` 的 `injury.max_lambda_adjustment`（默认 0.40）时截断。报告「调整出处」会写请求值、采用值、出处和时间。

`data/raw/<日期>/injury_override_<主队>_vs_<客队>.json` 在校验通过时优先于 `injuries.json`。会改变 λ 的覆盖同样要有 `source` 和 `captured_at`（或原来的 `collected_at`）。缺了这些的文件会被拒绝，模型不采用。
