# Walk-forward 1X2 scores 2026-12-07

Model version: 0.10.0
Baseline model version: 0.9.8
DC params file: None
DC params mode: refit_on_matches_before_each_window

| Model | n | Brier | log-loss | RPS | mean predicted draw |
| --- | ---: | ---: | ---: | ---: | ---: |
| Dixon-Coles | 10318 | 0.597329 | 1.000932 | 0.204633 | 0.243021 |
| De-vigged closing market | 10318 | 0.576658 | 0.969035 | 0.19512 | 0.249362 |
| Market/DC lambda blend | 10318 | 0.589334 | 0.988138 | 0.200659 | 0.237904 |
| v0.9.8 corrections | 10318 | 0.588858 | 0.989089 | 0.199409 | 0.309649 |

Actual draw rate on the paired matches: 0.253731
Walk-forward market-weight counts (weight:windows): 0:14, 0.25:14, 0.5:16, 0.75:21, 1:29
Lower Brier, log-loss, and RPS are better. These are historical out-of-sample scores.
