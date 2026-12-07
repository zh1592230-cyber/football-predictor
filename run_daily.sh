#!/usr/bin/env bash
# Local daily pre-match run. Aligns with .github/workflows/daily_jingcai.yml.
# The script keeps pipeline output and the results refresh on this machine.
# Actions uses the same order, then commits those files so the runner disk
# is not the only copy. See AUTOMATION.md.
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

DAY="${DAY:-$(TZ=Asia/Shanghai date +%F)}"
mkdir -p data/logs

SOURCE_MODE="${DATA_SOURCE:-auto}"
if [ "$OFFLINE" -eq 1 ]; then
  echo "==== $(date -Is) pipeline offline date=$DAY ===="
  python -m src.pipeline --date "$DAY" --offline 2>&1 | tee "data/logs/pipeline_${DAY}.log"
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
echo "==== done ===="
