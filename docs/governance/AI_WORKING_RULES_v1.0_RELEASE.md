# AI Working Rules v1.0 Release Note

Status: ACTIVE
Scope: BASELINE-001 Governance
Date: 2027-01-02

## Why this version exists
BASELINE-001 measures the frozen v0.9.8 model in the real environment. It is not an optimization phase.

These rules establish a controlled operating framework to prevent external AI tools, automation, or well-intended code cleanup from silently changing benchmark conditions or compromising reproducibility.

## Problems addressed
- Chat history or external model output being mistaken for project evidence.
- Automated commits being treated as official benchmark records without human review.
- Parameter tuning after poor results, which would invalidate the baseline.
- Missing data being filled with guesses instead of recorded as observations.
- Historical benchmark artifacts being modified instead of preserved.

## Operating mode
**Evidence Collection Mode**

The project must:
- Preserve the first pre-match prediction snapshots.
- Append verified match results only.
- Maintain the Observation Registry.
- Track data coverage and quality gaps.
- Report benchmark metrics including Brier Score, Log Loss, RPS, Calibration, and Failure Modes.

## Change rule
This rules version is frozen for BASELINE-001. The freeze applies to this governance document, not to evidence collection or approved project work.

Any modification to these rules requires:
1. An approved Change Request.
2. A new rules version.
3. Preserved history of the previous version.

Do not silently rewrite AI Working Rules v1.0.
