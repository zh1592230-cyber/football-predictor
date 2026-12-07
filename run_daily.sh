#!/usr/bin/env bash
# Local daily pre-match run. Aligns with .github/workflows/daily_jingcai.yml.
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
      ;;
  esac
done

DAY="${DAY:-$(TZ=Asia/Shanghai date +%F)}"
mkdir -p data/logs

if [ "$OFFLINE" -eq 1 ]; then
  echo "==== $(date -Is) pipeline offline date=$DAY ===="
  python -m src.pipeline --date "$DAY" --offline 2>&1 | tee "data/logs/pipeline_${DAY}.log"
  echo "==== done ===="
  exit 0
fi

if [ -z "${THE_ODDS_API_KEY:-}" ] || [ -z "${FOOTBALL_DATA_API_KEY:-}" ]; then
  echo "Skipping daily run: THE_ODDS_API_KEY or FOOTBALL_DATA_API_KEY is unset."
  echo "Use ./run_daily.sh ${DAY} --offline to score data/raw/${DAY} without calling APIs."
  exit 0
fi

echo "==== $(date -Is) pipeline date=$DAY ===="
python -m src.pipeline --date "$DAY" 2>&1 | tee "data/logs/pipeline_${DAY}.log"
echo "==== done ===="
