# Correct-score walk-forward 2026-12-09

Research probabilities only. Production default remains v0.9.8.

The hybrid rows in the tables below are the pre-reconciliation measurement: the reported 1X2 is v0.9.8, and the score matrix was not yet fit to that marginal. The revised study, with one distribution per match and per-league rho on cross-league fixtures, is `scoreline_2026-12-10.md`.

Selected opt-in variant: `hybrid_clean_cal`.
Settings file: `configs/MODEL_settings_v0.11.0-exp.json`.

## Why the total-goals blend does not move lambda

- estimate_lambda uses a fixed base total of 2.55 and the 1X2 prices only. Market over/under never enters that function.
- Public mode does have a de-vigged over 2.5 at predict time: sporttery total-goals prices become over_implied, then market_totals_from_odds stores over_2.5, and the pipeline passes that dict into predict.
- totals_blend_weight rescales score-matrix cells. It does not change lambda. The ratio is clamped to [0.5, 1.8] and mixed with weight 0.27, and this step runs before the draw alignment.
- draw_protect multiplies the draw probability. align_matrix_to_outcomes then scales every draw cell, including 0-0 and 1-1, up to that probability. That puts mass back on low scores and pulls over 2.5 down.
- base_rho -0.105 raises the Dixon-Coles factors on 0-0 and 1-1. The common-score prior multiplies 1-1 by 1.35 and 0-0 by 1.20 before the alignment.
- league_draw_boost has no 欧冠 key, so that multiplier is 1.0 on these fixtures. The continental 1.07 entry is not used.
- The fixed Elo draw of 0.24 is blended at elo_blend_weight 0.16 when both ratings exist, which on a near-even tie adds another draw push before draw_protect.

Champions League fixtures in the 2026-12-09 report: n=7.

| Stage | mean over 2.5 | mean P(1-1) | mean P(0-0) |
| --- | ---: | ---: | ---: |
| independent_poisson | 0.5230 | 0.1106 | 0.0629 |
| dixon_coles_rho | 0.5230 | 0.1222 | 0.0745 |
| extreme_total_decay | 0.5083 | 0.1259 | 0.0768 |
| totals_reweight | 0.5569 | 0.1134 | 0.0691 |
| common_score_prior | 0.5478 | 0.1188 | 0.0698 |
| after_draw_alignment | 0.5288 | 0.1390 | 0.0820 |

Mean market over 2.5 on these 7 Champions League fixtures: 0.6880.

| Ablation | mean over 2.5 | mean P(1-1) | mean P(0-0) |
| --- | ---: | ---: | ---: |
| v0.9.8 | 0.528799 | 0.139002 | 0.081968 |
| draw_protect_1 | 0.549272 | 0.114897 | 0.067715 |
| no_league_draw_boost | 0.528799 | 0.139002 | 0.081968 |
| rho_0 | 0.527573 | 0.130946 | 0.072113 |
| no_common_score | 0.537046 | 0.133912 | 0.081994 |
| no_totals_reweight | 0.482511 | 0.150438 | 0.088649 |
| no_elo_blend | 0.529065 | 0.139234 | 0.081883 |
| no_market_blend | 0.526571 | 0.142015 | 0.083612 |
| no_stacked_draw_corrections | 0.522957 | 0.122225 | 0.074489 |
| lambda_calibrated_clean_matrix | 0.688029 | 0.091655 | 0.03755 |

## Walk-forward

Leagues: BL1, DED, ELC, FL1, PD, PL, PPL, SA. Matches in those files: 12872. Paired out-of-sample rows are the n column. Scored dates: 2023-02-01 .. 2026-12-07.

| Variant | n | top1 | top3 | scoreline log-loss | O/U2.5 Brier | mean predicted goals | mean actual goals | 1X2 Brier | 1X2 log-loss | 1X2 RPS |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| De-vigged market (1X2 and totals only) | 10395 | — | — | — | 0.237231 | — | 2.808562 | 0.577118 | 0.969724 | 0.195292 |
| Naive historical top scores | 10395 | 0.118038 | 0.295430 | 3.034910 | 0.246849 | 2.757023 | 2.808562 | 0.650197 | 1.074480 | 0.230234 |
| v0.9.8 | 10395 | 0.129389 | 0.324868 | 2.969086 | 0.249941 | 2.453982 | 2.808562 | 0.589113 | 0.989466 | 0.199505 |
| Market/DC lambda blend | 10395 | 0.123425 | 0.332275 | 2.938515 | 0.247235 | 2.673655 | 2.808562 | 0.589676 | 0.988745 | 0.200781 |
| Dixon-Coles | 10395 | 0.123521 | 0.323232 | 2.953221 | 0.248271 | 2.749620 | 2.808562 | 0.597503 | 1.001231 | 0.204666 |
| v0.9.8 + lambda scaled to market total | 10395 | 0.129485 | 0.332852 | 2.926868 | 0.241013 | 2.554804 | 2.808562 | 0.587813 | 0.987666 | 0.199087 |
| v0.9.8 + lambda scale and totals reweight | 10395 | 0.129966 | 0.332083 | 2.925891 | 0.240498 | 2.564737 | 2.808562 | 0.587661 | 0.987448 | 0.199054 |
| Dixon-Coles + lambda scaled to market total | 10395 | 0.130544 | 0.334007 | 2.917988 | 0.237221 | 2.810523 | 2.808562 | 0.595915 | 0.998509 | 0.204259 |
| Dixon-Coles + per-league lambda scale | 10395 | 0.121886 | 0.321597 | 2.964979 | 0.251236 | 2.798078 | 2.808562 | 0.598167 | 1.002554 | 0.204779 |
| Dixon-Coles + per-league scale + market total | 10395 | 0.130544 | 0.334007 | 2.917985 | 0.237216 | 2.810492 | 2.808562 | 0.595908 | 0.998499 | 0.204258 |
| Market lambda, league rho, no draw stack | 10395 | 0.123617 | 0.327273 | 2.953816 | 0.250033 | 2.631566 | 2.808562 | 0.588486 | 0.987192 | 0.200151 |
| Market lambda scaled to total, league rho, no draw stack | 10395 | 0.126984 | 0.332949 | 2.915123 | 0.237231 | 2.809450 | 2.808562 | 0.588897 | 0.988015 | 0.200478 |
| v0.9.8 1X2, Dixon-Coles score matrix | 10395 | 0.123521 | 0.323232 | 2.953221 | 0.248271 | 2.749620 | 2.808562 | 0.589113 | 0.989466 | 0.199505 |
| v0.9.8 1X2, Dixon-Coles matrix scaled to total | 10395 | 0.130544 | 0.334007 | 2.917988 | 0.237221 | 2.810523 | 2.808562 | 0.589113 | 0.989466 | 0.199505 |
| v0.9.8 1X2, Dixon-Coles matrix with league scale | 10395 | 0.121886 | 0.321597 | 2.964979 | 0.251236 | 2.798078 | 2.808562 | 0.589113 | 0.989466 | 0.199505 |
| v0.9.8 1X2, calibrated market-lambda matrix | 10395 | 0.126984 | 0.332949 | 2.915123 | 0.237231 | 2.809450 | 2.808562 | 0.589113 | 0.989466 | 0.199505 |

## Settled forward samples

Stored reports do not keep the Jingcai total-goals price. Forward over/under prices are the football-data.co.uk closing 2.5 line joined on club names when the dates are within two days. Dixon-Coles rates, when both clubs sit in one league block, come from configs/dc_params_2026-12-07.json, whose samples end between 2026-11-29 and 2026-12-03. Those rates are not a pure holdout for matches on or before that end date. The walk-forward table is the selection sample. Matches whose clubs do not share a fitted league are scored from the stored lambda instead.

Settled matches: 34. Issued score labels, from the stored top scores across model versions {'0.9.5': 9, '0.9.6': 5, '0.9.7': 9, '0.9.8': 11}: top1 0.176471, top3 0.411765. Closing totals joined from football-data.co.uk: 32. A v0.9.8 replay of the stored lambdas matched the stored top-score label on 21 matches (max absolute probability gap 0.049). The replay gap is expected where the stored report used an earlier settings file.

| Variant | n | top1 | top3 | scoreline log-loss | O/U2.5 Brier | mean predicted goals | mean actual goals | 1X2 Brier | 1X2 log-loss | 1X2 RPS |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| De-vigged market (1X2 and totals only) | 34 | — | — | — | 0.258441 | — | 2.705882 | 0.617754 | 1.037638 | 0.217750 |
| Naive historical top scores | 34 | 0.147059 | 0.294118 | 2.790256 | 0.255199 | 2.924550 | 2.705882 | 0.642762 | 1.063788 | 0.224748 |
| v0.9.8 | 34 | 0.147059 | 0.352941 | 2.739218 | 0.253192 | 2.500739 | 2.705882 | 0.613869 | 1.037994 | 0.216825 |
| Market/DC lambda blend | 34 | 0.205882 | 0.411765 | 2.776966 | 0.244943 | 2.717637 | 2.705882 | 0.620026 | 1.052778 | 0.218897 |
| Dixon-Coles | 34 | 0.235294 | 0.411765 | 2.770039 | 0.248754 | 2.932822 | 2.705882 | 0.585233 | 0.995177 | 0.202866 |
| v0.9.8 + lambda scaled to market total | 34 | 0.147059 | 0.382353 | 2.754339 | 0.256512 | 2.747506 | 2.705882 | 0.609861 | 1.031692 | 0.215666 |
| v0.9.8 + lambda scale and totals reweight | 34 | 0.147059 | 0.352941 | 2.755088 | 0.256743 | 2.759658 | 2.705882 | 0.609746 | 1.031461 | 0.215643 |
| Dixon-Coles + lambda scaled to market total | 34 | 0.176471 | 0.382353 | 2.768361 | 0.259646 | 3.057442 | 2.705882 | 0.592364 | 1.007040 | 0.203818 |
| Dixon-Coles + per-league lambda scale | 34 | 0.147059 | 0.411765 | 2.838031 | 0.265434 | 3.255742 | 2.705882 | 0.594512 | 1.007133 | 0.206291 |
| Dixon-Coles + per-league scale + market total | 34 | 0.176471 | 0.382353 | 2.762545 | 0.260602 | 3.088974 | 2.705882 | 0.595054 | 1.009778 | 0.205545 |
| Market lambda, league rho, no draw stack | 34 | 0.147059 | 0.382353 | 2.817062 | 0.249720 | 2.654244 | 2.705882 | 0.637416 | 1.086621 | 0.226982 |
| Market lambda scaled to total, league rho, no draw stack | 34 | 0.117647 | 0.411765 | 2.862888 | 0.259646 | 3.054563 | 2.705882 | 0.637814 | 1.086207 | 0.227092 |
| v0.9.8 1X2, Dixon-Coles score matrix | 34 | 0.235294 | 0.411765 | 2.770039 | 0.248754 | 2.932822 | 2.705882 | 0.613869 | 1.037994 | 0.216825 |
| v0.9.8 1X2, Dixon-Coles matrix scaled to total | 34 | 0.176471 | 0.382353 | 2.768361 | 0.259646 | 3.057442 | 2.705882 | 0.613869 | 1.037994 | 0.216825 |
| v0.9.8 1X2, Dixon-Coles matrix with league scale | 34 | 0.147059 | 0.411765 | 2.838031 | 0.265434 | 3.255742 | 2.705882 | 0.613869 | 1.037994 | 0.216825 |
| v0.9.8 1X2, calibrated market-lambda matrix | 34 | 0.117647 | 0.411765 | 2.862888 | 0.259646 | 3.054563 | 2.705882 | 0.613869 | 1.037994 | 0.216825 |

The eight-league 1X2 scores sit next to the 2026-12-07 walk-forward (n=10318): v0.9.8 Brier 0.589113 versus 0.588858, log-loss 0.989466 versus 0.989089, RPS 0.199505 versus 0.199409. The extra rows are matches that entered the last windows after that report, through 2026-12-07.

On these 10395 rows the selected matrix cuts scoreline log-loss from 2.969086 to 2.915123 and moves mean predicted goals from 2.454 to 2.809, against 2.809 actual. Its 1X2 scores are the v0.9.8 scores. `clean_market_lambda_cal` has the same scoreline log-loss and a slightly better 1X2 Brier and log-loss, but a worse RPS (0.200478 versus 0.199505), so it is not selected. `v098_lambda_cal_reweight` improves all three 1X2 scores and the scoreline (2.925891) and is the best variant that also improves 1X2; the selection rule still prefers the lower scoreline.

Walk-forward rho is refit on matches before each window. The settings file reads rho from `configs/dc_params_2026-12-07.json` for later matches.

## Later, once about 200 forward samples exist

Do not make this file the default on the strength of the 34 settled reports. On that slice the selected matrix has a worse scoreline log-loss (2.862888 versus 2.739218 for the v0.9.8 replay) and a higher mean predicted total (3.055 versus 2.706 actual). Those reports were produced by settings 0.9.5 through 0.9.8, and 32 of the 34 could be joined to a football-data.co.uk closing total. Dixon-Coles rates for the same 34 are not a pure holdout.

Keep v0.9.8 as the production default until a later walk-forward, refit only on matches before each window, still prefers an opt-in file on scoreline log-loss without a worse 1X2 Brier, log-loss, or RPS, and the forward sample is large enough to show the same direction. The Jingcai 比分 blend cannot be judged on the football-data.co.uk history. Revisit that weight when about 200 settled forward samples have stored 比分 prices. Until then leave `correct_score_blend_weight` at 0.
