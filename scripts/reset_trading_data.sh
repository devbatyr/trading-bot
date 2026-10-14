#!/usr/bin/env bash
# Clean start of trading data (ROADMAP phase 0): TRUNCATE trade_signals, signal_outcomes, trader_actions,
# executed_trades, calibration_logs. Old data is NOT migrated or backed up by this script.
#
# DESTRUCTIVE. Requires explicit confirmation: you must type the database name (interactive),
# or pass it with --confirm <dbname> (non-interactive). Use --print-only to see the SQL and target
# without touching anything.
#
#   DATABASE_URL=postgresql://user:pass@host:5432/trading scripts/reset_trading_data.sh
#   DATABASE_URL=... scripts/reset_trading_data.sh --confirm trading
#   DATABASE_URL=... scripts/reset_trading_data.sh --print-only
#
# CASCADE also empties tables that reference these (market_contexts). Sequences are reset.
# Stop the services (docker compose stop / scale deployments to 0) before running it.
set -euo pipefail

CONFIRM=""
PRINT_ONLY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --confirm) CONFIRM="${2:-}"; shift 2 ;;
    --print-only) PRINT_ONLY=1; shift ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

if [ -z "${DATABASE_URL:-}" ]; then
  echo "DATABASE_URL is not set. Refusing to guess the target database." >&2
  exit 2
fi

# SQLAlchemy-style URLs (postgresql+psycopg2://) -> libpq URL
PSQL_URL="${DATABASE_URL/+psycopg2/}"

# user:pass@host:port/db -> show everything but the password
TARGET="$(printf '%s' "$PSQL_URL" | sed -E 's#^[a-z]+://([^:@/]+)(:[^@]*)?@#\1@#')"
DB_NAME="$(printf '%s' "$PSQL_URL" | sed -E 's#^.*/([^/?]+)(\?.*)?$#\1#')"

SQL="TRUNCATE TABLE trade_signals, signal_outcomes, trader_actions, executed_trades, calibration_logs RESTART IDENTITY CASCADE;"

echo "Target : ${TARGET}"
echo "SQL    : ${SQL}"

if [ "$PRINT_ONLY" -eq 1 ]; then
  echo "--print-only: nothing executed."
  exit 0
fi

if [ -z "$CONFIRM" ]; then
  echo
  echo "This permanently deletes all signals, outcomes, trader actions, trades and calibration logs."
  read -r -p "Type the database name (${DB_NAME}) to confirm: " CONFIRM
fi

if [ "$CONFIRM" != "$DB_NAME" ]; then
  echo "Confirmation does not match database name '${DB_NAME}'. Aborted, nothing changed." >&2
  exit 1
fi

if ! command -v psql >/dev/null 2>&1; then
  echo "psql not found in PATH." >&2
  exit 2
fi

psql "$PSQL_URL" -v ON_ERROR_STOP=1 -c "$SQL"
echo "Done: trading data reset."
