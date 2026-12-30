# External Model Governance (adopted 2026-12-30)

## Positioning
- BASELINE-001 is the only official prediction record and benchmark.
- Market implied probabilities are the market baseline.
- Grok is an external benchmark competitor, not a model component.

## Rules
1. Comparison only: Grok enters the Brier / log loss / RPS comparison table
   only when a verified pre-match record exists (generated before the first
   kickoff of the batch, probabilities fixed and auditable). Otherwise mark:
   Grok: Not comparable (no verified pre-match record).
2. Borrow methods, not conclusions: injury source coverage, player
   availability structure, risk grading (e.g. Avoid), sentiment aggregation
   may be studied for CR-001. Before entering the model: implement in our
   own data structure, keep the frozen model unchanged, run A/B replay, and
   adopt only if metrics improve over a sustained sample.
3. No parameter sync: draw_protect, upset_floor, base_rho, weights and
   thresholds come only from our own version control. External parameter
   changes are never migrated directly.
4. External models are a Hypothesis source, never an Evidence source.
   An idea from Grok may start a study; adoption depends only on our own
   replay, benchmark and statistics.

## Summary
BASELINE-001 exists to build an independent, reproducible, auditable
prediction and backtest system. Information from Grok serves only as
comparison or research hypothesis, and must not replace or contaminate
the baseline.
