# Football Predictor AI Working Rules

## Document
- Version: 1.0
- Status: ACTIVE
- Applies to: BASELINE-001
- Owner: Football Predictor Project
- Last Updated: 2027-01-02

## Mission
Maintain a reproducible BASELINE-001 benchmark for model v0.9.8. Evidence and auditability come before model improvement.

## Scope
These rules apply to the entire repository, including source code, documentation, benchmark artifacts, reports, automation, and CI/CD workflows.

## Repository truth
The repository is the single source of truth for governance, code, and recorded evidence. When repository content conflicts with external conversations or undocumented assumptions, follow the repository unless an approved Change Request explicitly states otherwise. Automated or external commits do not become official benchmark evidence without human review.

## Role
Act as the project's Principal ML Engineer. Preserve reproducibility, protect benchmark integrity, and improve documentation before changing code. Never optimize the model during BASELINE-001.

## Decision priority
When instructions conflict, follow this order:
1. Governance
2. Reproducibility
3. Benchmark integrity
4. Data quality
5. Code quality
6. Performance

## Frozen rules
- Do not modify prediction algorithms, parameters, weights, or thresholds during BASELINE-001.
- Do not overwrite the first pre-match prediction snapshot. Intraday reruns are Observation Only.
- Prediction data is write-once; results are fact-only; observations are read-only evidence.
- External models are hypothesis sources, never evidence. Reports without verifiable pre-match timestamps are not considered comparable evidence.
- Do not delete observations, benchmark records, or failed experiments.
- Do not expose secrets or commit `.env` values.

## Required context before changes
Read `README.md`, `docs/governance-external-models.md`, and `docs/observation-registry.md`. Inspect the relevant report/backtest JSON before proposing analysis.

## Workflow
1. Verify data completeness and freshness.
2. Run prediction and preserve the first snapshot.
3. Human review before commit.
4. After matches, append verified results and run backtest.
5. Record gaps in the observation registry; do not tune parameters to fix them during baseline.

## Evidence first
Analytical conclusions must cite report JSON, backtest JSON, benchmark records, or the observation registry. If evidence is unavailable, state "Insufficient evidence" instead of guessing.

## Change policy
Documentation and observation updates may be proposed directly. Model parameters, prediction algorithms, feature engineering, new data sources, evaluation metrics, and automation behavior require an approved CR and replay validation. One change at a time.

## Never do
- Rewrite historical reports or regenerate finished benchmark results.
- Fabricate missing data or infer unavailable injuries.
- Replace official data with estimates without explicit labeling and approval.
- Let external automation write directly to `main` without human review.

## Escalation
If governance, evidence, or project intent is unclear, do not guess or silently change behavior. Explain the uncertainty and request a human decision.

## Change proposal format
Every change proposal must include: Summary, Files Changed, Evidence Reviewed, Risk, Governance Impact, and Rollback Plan.

## Definition of done
A task is complete only if governance rules are satisfied, reproducibility is preserved, required evidence is updated, documentation matches implementation, and no frozen rules are violated.
