#!/usr/bin/env bash
# Local daily pre-match run. Same order as .github/workflows/daily_jingcai.yml:
# pipeline, results refresh, then python -m src.persist commit.
# The commit uses the persist allowlist and secret guard. It stays on the
# current branch and is not pushed. Actions pushes that commit.
# See AUTOMATION.md.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

if [ -d .venv ]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
fi
if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

export DAILY_RUN_STARTED_AT="${DAILY_RUN_STARTED_AT:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}"

OFFLINE=0
EXPLICIT_DAY=0
DAY=""
for arg in "$@"; do
  case "$arg" in
    --offline)
      OFFLINE=1
      ;;
    *)
      if [ -n "$DAY" ]; then
        echo "Unexpected argument: $arg" >&2
        exit 2
      fi
      DAY="$arg"
      EXPLICIT_DAY=1
      ;;
  esac
done

if [ "$EXPLICIT_DAY" -eq 1 ]; then
  DAY=$(python -m src.daily_slot --event manual --date "$DAY")
else
  DAY=$(python -m src.daily_slot --event "${GITHUB_EVENT_NAME:-manual}")
fi
mkdir -p data/logs

SOURCE_MODE="${DATA_SOURCE:-auto}"
if [ "$OFFLINE" -eq 1 ]; then
  echo "==== $(date -Is) pipeline offline date=$DAY ===="
  python -m src.pipeline --date "$DAY" --offline 2>&1 | tee "data/logs/pipeline_${DAY}.log"
elif [ "$SOURCE_MODE" = "manual" ]; then
  echo "==== $(date -Is) pipeline manual date=$DAY ===="
  DATA_SOURCE=manual python -m src.pipeline --date "$DAY" 2>&1 | tee "data/logs/pipeline_${DAY}.log"
elif [ "$SOURCE_MODE" = "keys" ] && { [ -z "${THE_ODDS_API_KEY:-}" ] || [ -z "${FOOTBALL_DATA_API_KEY:-}" ]; }; then
  echo "Skipping live pipeline: THE_ODDS_API_KEY or FOOTBALL_DATA_API_KEY is unset."
elif [ "$SOURCE_MODE" = "public" ] || { [ "$SOURCE_MODE" = "auto" ] && { [ -z "${THE_ODDS_API_KEY:-}" ] || [ -z "${FOOTBALL_DATA_API_KEY:-}" ]; }; }; then
  echo "==== $(date -Is) pipeline public date=$DAY ===="
  if [ -z "${THE_ODDS_API_KEY:-}" ] || [ -z "${FOOTBALL_DATA_API_KEY:-}" ]; then
    echo "THE_ODDS_API_KEY or FOOTBALL_DATA_API_KEY is unset; using public sources."
  else
    echo "DATA_SOURCE=public; using public sources."
  fi
  DATA_SOURCE=public python -m src.pipeline --date "$DAY" 2>&1 | tee "data/logs/pipeline_${DAY}.log"
else
  echo "==== $(date -Is) pipeline date=$DAY ===="
  python -m src.pipeline --date "$DAY" 2>&1 | tee "data/logs/pipeline_${DAY}.log"
fi

if [ "$EXPLICIT_DAY" -eq 1 ]; then
  SYNC_ARGS=(--sync --date "$DAY")
else
  SYNC_ARGS=(--sync-recent)
fi
if [ "$OFFLINE" -eq 1 ]; then
  SYNC_ARGS+=(--no-network)
fi
echo "==== $(date -Is) results sync ===="
python -m src.backtest.runner "${SYNC_ARGS[@]}"
echo "==== $(date -Is) persist allowlisted outputs ===="
python -m src.persist commit --day "$DAY"
echo "==== done ===="
