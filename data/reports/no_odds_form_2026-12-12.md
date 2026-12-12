# No-odds and goal-form walk-forward 2026-12-12

Generated at: 2026-12-11T23:50:50.230529+00:00
Baseline model: v0.9.8
Production settings: configs/MODEL_settings_v0.9.8.json
Production release: 0.9.8

Research probabilities from an offline walk-forward. The production default is unchanged.

History matches: 12885. Seasons: 2223, 2324, 2425, 2526, 2627. Download errors: 0.

## Findings

- Paired sample n=10408. De-vigged closing 1X2 is the lowest Brier, log-loss, and RPS (0.577320, 0.969998, 0.195342).
- Market-off v0.9.8 is worse than market-blended v0.9.8 on 1X2 log-loss in every league. The largest gap is PPL (+0.133805). The smallest is ELC (+0.041969).
- Validation-selected last-5 goal form changes 1X2 log-loss by -0.018336 on market-off v0.9.8 (Brier -0.012405) and by -0.000991 on market-blended v0.9.8 (Brier -0.000817). The market-blend scoreline log-loss changes by +0.007637. Dixon-Coles log-loss changes by +0.002179.
- The absolute market-off log-loss change is larger than the market-blend change. Most of that recent-goal signal is already in the closing prices.
- The lowest-loss validation-selected form row is v098_market_form. Market-off form log-loss is still above market-blended v0.9.8.
- On the fixed grid, the lowest market-off 1X2 log-loss is grid:v098_no_odds:0.4:0.5 (1.052899). That point is a sensitivity check, not the selected result.
- On the fixed grid, the lowest market-blend 1X2 log-loss is grid:v098_market:0.4:0.5 (0.987807). That point is a sensitivity check, not the selected result.
- The settled forward sample has n=32. Form weights were not fit on it. On that slice, market-off log-loss changes by +0.010559 and market-blend log-loss changes by +0.012643. This sample was not used to choose weights or the production default.
- Goal-form weight was re-selected on 94 windows. Market-off left the goals weight at 0 on 8 of them.
- Market-blended v0.9.8 mean predicted goals are 2.454 against mean actual goals 2.809.
- Production settings stay on v0.9.8. These are research probabilities.

## Method

- Eight leagues only: PL, ELC, PD, SA, BL1, FL1, DED, PPL.
- Each window is fit only on matches dated before the window. Form weights are chosen on a trailing validation slice that also ends before the window.
- v0.9.8 with market inputs off uses league-average home and away goals from that past slice as lambdas. It does not read the closing 1X2 or the closing over/under 2.5 prices. Elo still uses earlier results.
- v0.9.8 with market blend is the stacked v0.9.8 path: market-implied lambdas, 1X2 blend, and over/under 2.5 reweight. It does not apply the W/D/L lambda multiplier. That matches the 2026-12-07 walk-forward replay.
- Goal form adjusts lambdas from the previous five matches, strictly before the match date. The same calendar day is excluded. Venue form uses the home club's previous home matches and the away club's previous away matches.
- The goals weight and the venue weight are a seven-point grid. The validation objective is 1X2 log-loss. A tie keeps the smaller weight, so no adjustment wins a tie.
- The fixed grid is also scored on the test windows as a sensitivity check. It is not used to crown a variant. The validation-selected row is the form result.
- The de-vigged market has 1X2 and, when both prices exist, over/under 2.5. It has no scoreline distribution in these files, so its scoreline cells are empty.
- These are research probabilities.

## Pooled paired sample

| Variant | n | 1X2 Brier | 1X2 log-loss | 1X2 RPS | scoreline log-loss | top-1 | top-3 | O/U 2.5 Brier | O/U n | mean predicted goals | mean actual goals |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| De-vigged closing market | 10408 | 0.577320 | 0.969998 | 0.195342 |  |  |  | 0.237263 | 10408 |  | 2.808609 |
| Dixon-Coles | 10408 | 0.597647 | 1.001432 | 0.204702 | 2.953607 | 0.123463 | 0.323117 | 0.248332 | 10408 | 2.749490 | 2.808609 |
| Dixon-Coles + validation-selected goal form | 10408 | 0.598594 | 1.003611 | 0.205127 | 2.964004 | 0.121829 | 0.321868 | 0.249636 | 10408 | 2.737168 | 2.808609 |
| Market/DC lambda blend | 10408 | 0.589926 | 0.989074 | 0.200854 | 2.938898 | 0.123271 | 0.332148 | 0.247248 | 10408 | 2.673552 | 2.808609 |
| v0.9.8 with market blend | 10408 | 0.589299 | 0.989712 | 0.199556 | 2.969369 | 0.129420 | 0.324750 | 0.249941 | 10408 | 2.453964 | 2.808609 |
| v0.9.8 market blend + validation-selected goal form | 10408 | 0.588482 | 0.988721 | 0.199241 | 2.977006 | 0.127210 | 0.324366 | 0.250328 | 10408 | 2.436479 | 2.808609 |
| v0.9.8 with market inputs off | 10408 | 0.650593 | 1.075260 | 0.225687 | 3.052950 | 0.119812 | 0.288048 | 0.250678 | 10408 | 2.540276 | 2.808609 |
| v0.9.8 market inputs off + validation-selected goal form | 10408 | 0.638188 | 1.056924 | 0.219489 | 3.028029 | 0.119716 | 0.291795 | 0.252341 | 10408 | 2.485476 | 2.808609 |

## Where market-off v0.9.8 loses the most

Delta is market-off v0.9.8 minus market-blended v0.9.8. A positive log-loss delta means the market-off model is worse.

| League | n | market-off log-loss | market-blend log-loss | log-loss delta | Brier delta | RPS delta |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| PPL | 1077 | 1.060365 | 0.926560 | 0.133805 | 0.095166 | 0.041013 |
| SA | 1422 | 1.074568 | 0.979312 | 0.095256 | 0.066286 | 0.029480 |
| DED | 996 | 1.056590 | 0.962109 | 0.094481 | 0.066252 | 0.030889 |
| PD | 1409 | 1.066778 | 0.974911 | 0.091867 | 0.066682 | 0.027025 |
| PL | 1425 | 1.076795 | 0.988928 | 0.087867 | 0.063130 | 0.026711 |
| BL1 | 977 | 1.070838 | 0.983121 | 0.087717 | 0.062192 | 0.027932 |
| FL1 | 1191 | 1.083793 | 1.003045 | 0.080748 | 0.058649 | 0.024750 |
| ELC | 1911 | 1.095954 | 1.053985 | 0.041969 | 0.031756 | 0.011622 |

## Per league: market-off, market-blended, and the validation-selected form row

The form column is `v098_market_form` everywhere. It is the validation-selected form variant with the lowest pooled 1X2 log-loss, not a league-by-league search.

| League | variant | n | 1X2 Brier | 1X2 log-loss | 1X2 RPS | scoreline log-loss | top-1 | top-3 | O/U 2.5 Brier | mean predicted goals | mean actual goals |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| BL1 | v0.9.8 with market inputs off | 977 | 0.646802 | 1.070838 | 0.226206 | 3.248013 | 0.108495 | 0.246673 | 0.238476 | 2.896627 | 3.210850 |
| BL1 | v0.9.8 with market blend | 977 | 0.584610 | 0.983121 | 0.198274 | 3.202832 | 0.119754 | 0.283521 | 0.250890 | 2.510273 | 3.210850 |
| BL1 | v0.9.8 market blend + validation-selected goal form | 977 | 0.584504 | 0.983600 | 0.198129 | 3.214756 | 0.108495 | 0.286592 | 0.251127 | 2.493849 | 3.210850 |
| DED | v0.9.8 with market inputs off | 996 | 0.637575 | 1.056590 | 0.221775 | 3.306634 | 0.114458 | 0.279116 | 0.239905 | 2.848753 | 3.223896 |
| DED | v0.9.8 with market blend | 996 | 0.571323 | 0.962109 | 0.190886 | 3.245894 | 0.123494 | 0.288153 | 0.249806 | 2.525799 | 3.223896 |
| DED | v0.9.8 market blend + validation-selected goal form | 996 | 0.569023 | 0.959330 | 0.190074 | 3.252597 | 0.113454 | 0.282129 | 0.249728 | 2.522546 | 3.223896 |
| ELC | v0.9.8 with market inputs off | 1911 | 0.664897 | 1.095954 | 0.228350 | 2.911872 | 0.137101 | 0.312402 | 0.255549 | 2.335400 | 2.578231 |
| ELC | v0.9.8 with market blend | 1911 | 0.633141 | 1.053985 | 0.216728 | 2.851692 | 0.143380 | 0.332287 | 0.249856 | 2.418007 | 2.578231 |
| ELC | v0.9.8 market blend + validation-selected goal form | 1911 | 0.634010 | 1.055437 | 0.217106 | 2.856043 | 0.141287 | 0.336996 | 0.250081 | 2.405709 | 2.578231 |
| FL1 | v0.9.8 with market inputs off | 1191 | 0.656600 | 1.083793 | 0.231527 | 3.091267 | 0.102435 | 0.264484 | 0.252168 | 2.581038 | 2.818640 |
| FL1 | v0.9.8 with market blend | 1191 | 0.597951 | 1.003045 | 0.206777 | 3.018437 | 0.101595 | 0.303107 | 0.251325 | 2.454323 | 2.818640 |
| FL1 | v0.9.8 market blend + validation-selected goal form | 1191 | 0.597156 | 1.002110 | 0.206397 | 3.020122 | 0.099076 | 0.300588 | 0.251665 | 2.441872 | 2.818640 |
| PD | v0.9.8 with market inputs off | 1409 | 0.644761 | 1.066778 | 0.222479 | 2.988634 | 0.135557 | 0.319375 | 0.255281 | 2.384132 | 2.688432 |
| PD | v0.9.8 with market blend | 1409 | 0.578079 | 0.974911 | 0.195454 | 2.887878 | 0.149042 | 0.371895 | 0.246512 | 2.427507 | 2.688432 |
| PD | v0.9.8 market blend + validation-selected goal form | 1409 | 0.576881 | 0.972939 | 0.195033 | 2.893238 | 0.148332 | 0.367637 | 0.245582 | 2.419908 | 2.688432 |
| PL | v0.9.8 with market inputs off | 1425 | 0.651519 | 1.076795 | 0.226745 | 3.107880 | 0.114386 | 0.260351 | 0.249232 | 2.685039 | 2.967719 |
| PL | v0.9.8 with market blend | 1425 | 0.588389 | 0.988928 | 0.200034 | 3.057088 | 0.120702 | 0.280702 | 0.254203 | 2.467736 | 2.967719 |
| PL | v0.9.8 market blend + validation-selected goal form | 1425 | 0.589062 | 0.989833 | 0.200257 | 3.074698 | 0.117895 | 0.280000 | 0.256080 | 2.434788 | 2.967719 |
| PPL | v0.9.8 with market inputs off | 1077 | 0.640375 | 1.060365 | 0.222879 | 3.016493 | 0.106778 | 0.287837 | 0.255209 | 2.446101 | 2.701021 |
| PPL | v0.9.8 with market blend | 1077 | 0.545209 | 0.926560 | 0.181866 | 2.842454 | 0.123491 | 0.358403 | 0.248355 | 2.453741 | 2.701021 |
| PPL | v0.9.8 market blend + validation-selected goal form | 1077 | 0.542581 | 0.923022 | 0.180894 | 2.850817 | 0.125348 | 0.357474 | 0.248286 | 2.435774 | 2.701021 |
| SA | v0.9.8 with market inputs off | 1422 | 0.650654 | 1.074568 | 0.223846 | 2.935039 | 0.122363 | 0.306610 | 0.252270 | 2.401542 | 2.583685 |
| SA | v0.9.8 with market blend | 1422 | 0.584368 | 0.979312 | 0.194366 | 2.821296 | 0.138537 | 0.358650 | 0.248665 | 2.425565 | 2.583685 |
| SA | v0.9.8 market blend + validation-selected goal form | 1422 | 0.582075 | 0.976239 | 0.193474 | 2.827750 | 0.144163 | 0.359353 | 0.249894 | 2.392264 | 2.583685 |

## Form lift by league

Delta is the form row minus its own baseline. Negative log-loss means the form adjustment improved that league.

| League | no-odds log-loss delta | no-odds Brier delta | market log-loss delta | market Brier delta | Dixon-Coles log-loss delta | Dixon-Coles Brier delta |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| BL1 | -0.019942 | -0.013278 | 0.000479 | -0.000106 | 0.004721 | 0.002558 |
| DED | -0.028942 | -0.020234 | -0.002779 | -0.002300 | -0.001382 | -0.001865 |
| ELC | -0.002328 | -0.001544 | 0.001452 | 0.000869 | 0.002156 | 0.001406 |
| FL1 | -0.014344 | -0.009600 | -0.000935 | -0.000795 | 0.005740 | 0.003115 |
| PD | -0.018811 | -0.012741 | -0.001972 | -0.001198 | 0.001334 | 0.000400 |
| PL | -0.015124 | -0.010099 | 0.000905 | 0.000673 | 0.005654 | 0.002935 |
| PPL | -0.038854 | -0.026374 | -0.003538 | -0.002628 | -0.001823 | -0.001042 |
| SA | -0.021874 | -0.014667 | -0.003073 | -0.002293 | 0.000364 | -0.000566 |

## Validation weight summary

| Regime | selections | selections with goals weight 0 | mean goals weight | mean venue weight |
| --- | ---: | ---: | ---: | ---: |
| v098_no_odds | 94 | 8 | 0.359574 | 0.404255 |
| v098_market | 94 | 23 | 0.287234 | 0.393617 |
| dc | 94 | 36 | 0.204255 | 0.276596 |

## Fixed-weight sensitivity on the test windows

Every grid point below is out of sample. The study does not choose the form result from this table.

| Grid point | n | 1X2 Brier | 1X2 log-loss | 1X2 RPS | scoreline log-loss | O/U 2.5 Brier | mean predicted goals |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| grid:dc:0.0:0.0 | 10408 | 0.597647 | 1.001432 | 0.204702 | 2.953607 | 0.248332 | 2.749490 |
| grid:dc:0.2:0.0 | 10408 | 0.596482 | 1.000079 | 0.204148 | 2.957936 | 0.248978 | 2.735437 |
| grid:dc:0.2:0.5 | 10408 | 0.596595 | 1.000197 | 0.204190 | 2.957561 | 0.248948 | 2.734739 |
| grid:dc:0.2:1.0 | 10408 | 0.597369 | 1.001337 | 0.204531 | 2.959713 | 0.249249 | 2.736467 |
| grid:dc:0.4:0.0 | 10408 | 0.598212 | 1.003600 | 0.204909 | 2.973696 | 0.250893 | 2.733672 |
| grid:dc:0.4:0.5 | 10408 | 0.597821 | 1.002856 | 0.204710 | 2.970870 | 0.250559 | 2.729135 |
| grid:dc:0.4:1.0 | 10408 | 0.599815 | 1.005930 | 0.205582 | 2.977067 | 0.251368 | 2.735798 |
| grid:v098_market:0.0:0.0 | 10408 | 0.589299 | 0.989712 | 0.199556 | 2.969369 | 0.249941 | 2.453964 |
| grid:v098_market:0.2:0.0 | 10408 | 0.588241 | 0.988363 | 0.199146 | 2.972397 | 0.249943 | 2.439447 |
| grid:v098_market:0.2:0.5 | 10408 | 0.588234 | 0.988333 | 0.199135 | 2.971421 | 0.249843 | 2.438392 |
| grid:v098_market:0.2:1.0 | 10408 | 0.588373 | 0.988520 | 0.199191 | 2.971615 | 0.249882 | 2.438354 |
| grid:v098_market:0.4:0.0 | 10408 | 0.587889 | 0.988049 | 0.199050 | 2.980634 | 0.250456 | 2.430748 |
| grid:v098_market:0.4:0.5 | 10408 | 0.587734 | 0.987807 | 0.198964 | 2.977931 | 0.250169 | 2.426999 |
| grid:v098_market:0.4:1.0 | 10408 | 0.588110 | 0.988332 | 0.199115 | 2.979019 | 0.250315 | 2.428640 |
| grid:v098_no_odds:0.0:0.0 | 10408 | 0.650593 | 1.075260 | 0.225687 | 3.052950 | 0.250678 | 2.540276 |
| grid:v098_no_odds:0.2:0.0 | 10408 | 0.642302 | 1.062786 | 0.221492 | 3.034784 | 0.251162 | 2.504774 |
| grid:v098_no_odds:0.2:0.5 | 10408 | 0.642260 | 1.062663 | 0.221432 | 3.033659 | 0.251075 | 2.503506 |
| grid:v098_no_odds:0.2:1.0 | 10408 | 0.642586 | 1.063165 | 0.221571 | 3.034410 | 0.251269 | 2.503831 |
| grid:v098_no_odds:0.4:0.0 | 10408 | 0.636129 | 1.053940 | 0.218508 | 3.025701 | 0.252598 | 2.478815 |
| grid:v098_no_odds:0.4:0.5 | 10408 | 0.635566 | 1.052899 | 0.218136 | 3.021727 | 0.252267 | 2.473723 |
| grid:v098_no_odds:0.4:1.0 | 10408 | 0.636611 | 1.054587 | 0.218629 | 3.024905 | 0.252773 | 2.477106 |

## Settled forward sample

Settled stored reports scored with weights chosen before each match's window. n=32.
Small settled sample. Weights are the walk-forward choice for the latest window that starts on or before the match, not a fit on these matches. Lambdas for the market regime are recomputed from the stored 1X2 probabilities without the W/D/L multiplier. Market-off lambdas are league means from matches dated before the match. Dixon-Coles, when present, is fit with xi fixed at 0.002 on matches dated before that league's earliest settled sample, so the sample results are not in the fit. The eight-league walk-forward is the selection sample.

| Variant | n | 1X2 Brier | 1X2 log-loss | 1X2 RPS | scoreline log-loss | top-1 | top-3 | O/U 2.5 Brier | O/U n | mean predicted goals | mean actual goals |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| De-vigged closing market | 32 | 0.584545 | 0.988046 | 0.196746 |  |  |  |  | 0 |  | 2.656250 |
| Dixon-Coles | 32 | 0.557498 | 0.947554 | 0.184475 | 2.677713 | 0.187500 | 0.375000 | 0.249073 | 32 | 2.957416 | 2.656250 |
| Dixon-Coles + validation-selected goal form | 32 | 0.583925 | 0.987265 | 0.197517 | 2.729199 | 0.187500 | 0.343750 | 0.246575 | 32 | 2.964207 | 2.656250 |
| v0.9.8 with market blend | 32 | 0.579229 | 0.981065 | 0.195243 | 2.630685 | 0.156250 | 0.281250 | 0.254446 | 32 | 2.489625 | 2.656250 |
| v0.9.8 market blend + validation-selected goal form | 32 | 0.590574 | 0.993708 | 0.200350 | 2.644093 | 0.156250 | 0.218750 | 0.247612 | 32 | 2.490101 | 2.656250 |
| v0.9.8 with market inputs off | 32 | 0.662157 | 1.092497 | 0.227126 | 2.747930 | 0.156250 | 0.343750 | 0.257969 | 32 | 2.666321 | 2.656250 |
| v0.9.8 market inputs off + validation-selected goal form | 32 | 0.666554 | 1.103056 | 0.228806 | 2.727725 | 0.156250 | 0.281250 | 0.242948 | 32 | 2.630100 | 2.656250 |

## Production default

Release 0.9.8, settings version 0.9.8, market blend 0.28, totals blend 0.27, config points at v0.9.8: True.
