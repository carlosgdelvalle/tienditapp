#!/usr/bin/env bash
# Isolated QA on Apple Containers. No production data, carrier SMS or PEY calls.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$ROOT/.env.staging"
LAB_DIR="$ROOT/.local/staging"
NETWORK="abarpay-staging"
DB="abarpay-staging-db"
API="abarpay-staging-api"
VOLUME="abarpay-staging-pgdata"
IMAGE="abarpay-staging:latest"
ACTION="${1:-up}"

if ! command -v container >/dev/null 2>&1; then
  echo "Apple Containers CLI 'container' is required" >&2
  exit 1
fi

ensure_settings() {
  if [[ ! -f "$ENV_FILE" ]]; then
    umask 077
    python3 - "$ENV_FILE" <<'PY'
import secrets
import sys
from pathlib import Path
path = Path(sys.argv[1])
path.write_text(
    "POSTGRES_DB=abarpay_staging\n"
    "POSTGRES_USER=abarpay_migrator\n"
    f"POSTGRES_PASSWORD={secrets.token_urlsafe(36)}\n"
    f"ABARPAY_RUNTIME_PASSWORD={secrets.token_urlsafe(36)}\n"
    f"ABARPAY_OWNER_CODE_KEY={secrets.token_urlsafe(48)}\n",
    encoding="utf-8",
)
PY
  fi
  if ! grep -q '^ABARPAY_PLATFORM_ADMIN_EMAIL=' "$ENV_FILE"; then
    printf 'ABARPAY_PLATFORM_ADMIN_EMAIL=owner@abarpay.test\n' >> "$ENV_FILE"
  fi
  if ! grep -q '^ABARPAY_PLATFORM_ADMIN_NAME=' "$ENV_FILE"; then
    printf 'ABARPAY_PLATFORM_ADMIN_NAME=EquipoQA\n' >> "$ENV_FILE"
  fi
  if ! grep -q '^ABARPAY_PLATFORM_ADMIN_PASSWORD=' "$ENV_FILE"; then
    python3 - "$ENV_FILE" <<'PY'
import secrets
import sys
with open(sys.argv[1], "a", encoding="utf-8") as env:
    env.write(f"ABARPAY_PLATFORM_ADMIN_PASSWORD={secrets.token_urlsafe(24)}\n")
PY
  fi
  chmod 600 "$ENV_FILE"
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
  : "${POSTGRES_DB:?}" "${POSTGRES_USER:?}" "${POSTGRES_PASSWORD:?}"
  : "${ABARPAY_RUNTIME_PASSWORD:?}" "${ABARPAY_OWNER_CODE_KEY:?}"
  : "${ABARPAY_PLATFORM_ADMIN_EMAIL:?}" "${ABARPAY_PLATFORM_ADMIN_PASSWORD:?}"
}

up() {
  ensure_settings
  mkdir -p "$LAB_DIR"
  chmod 700 "$LAB_DIR"
  rm -f "$LAB_DIR/sms-inbox.json" "$LAB_DIR/sms-inbox.json.tmp"

  container network inspect "$NETWORK" >/dev/null 2>&1 || container network create "$NETWORK"
  container volume inspect "$VOLUME" >/dev/null 2>&1 || container volume create "$VOLUME"
  container build --tag "$IMAGE" --file "$ROOT/Dockerfile" "$ROOT"

  if container inspect "$DB" >/dev/null 2>&1; then
    container start "$DB" >/dev/null
  else
    container run --detach --name "$DB" --network "$NETWORK" \
      --env-file "$ENV_FILE" \
      -e PGDATA=/var/lib/postgresql/data/pgdata \
      --mount "type=volume,source=$VOLUME,target=/var/lib/postgresql/data" \
      --mount "type=bind,source=$ROOT/migrations,target=/migrations,readonly" \
      --publish "127.0.0.1:55432:5432" \
      postgres:17
  fi

  for _ in $(seq 1 60); do
    if container exec "$DB" pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
  container exec "$DB" pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null

  for migration in \
    001_schema.sql 002_seed.sql 003_onboarding.sql \
    004_owner_phone.sql 005_employee_phone.sql 006_offline_cash.sql \
    007_mobile_inventory.sql 008_mobile_receiving.sql 009_pg_codi.sql 010_managed_pg.sql 011_pg_landing.sql 012_private_owner_enrollment.sql 013_console_parity.sql 014_console_operations.sql 015_console_followup.sql 018_owner_phone_transfer.sql 019_pg_till_handover.sql 020_receipt_damage.sql 021_fiado_payment_methods.sql 022_fiado_credit_controls.sql 023_purchase_suppliers_invoices.sql 024_management_lifecycle.sql 025_task_completion.sql 026_margin_reporting.sql 027_support_and_pey.sql; do
    container exec "$DB" psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
      -v ON_ERROR_STOP=1 -f "/migrations/$migration" >/dev/null
  done

  container exec -i "$DB" psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
    -v ON_ERROR_STOP=1 -v runtime_password="$ABARPAY_RUNTIME_PASSWORD" <<'SQL' >/dev/null
SELECT format('CREATE ROLE abarpay_runtime LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD %L', :'runtime_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'abarpay_runtime') \gexec
SELECT format('ALTER ROLE abarpay_runtime LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD %L', :'runtime_password') \gexec
GRANT abarpay_app TO abarpay_runtime;
SQL

  DB_IP="$(container inspect "$DB" | python3 -c 'import json, sys; d=json.load(sys.stdin)[0]; networks=d["status"].get("networks", []); print(next((n["ipv4Address"].split("/")[0] for n in networks if n.get("network") == "'"$NETWORK"'"), ""))')"
  if [[ -z "$DB_IP" ]]; then
    echo "Could not determine the private PostgreSQL address" >&2
    exit 1
  fi

  container stop "$API" >/dev/null 2>&1 || true
  container rm "$API" >/dev/null 2>&1 || true
  container run --detach --name "$API" --network "$NETWORK" \
    --uid "$(id -u)" --gid "$(id -g)" \
    --mount "type=bind,source=$LAB_DIR,target=/run/abarpay-lab" \
    --publish "127.0.0.1:8011:8000" \
    -e ABARPAY_RUNTIME=production \
    -e ABARPAY_INVENTORY_V2="${ABARPAY_INVENTORY_V2:-true}" \
    -e ABARPAY_INVENTORY_RECEIVING="${ABARPAY_INVENTORY_RECEIVING:-true}" \
    -e MODO_DEMO=false \
    -e SECURE_COOKIES=false \
    -e ABARPAY_STAGING_SIMULATED_SMS=true \
    -e ABARPAY_STAGING_INBOX=/run/abarpay-lab/sms-inbox.json \
    -e ABARPAY_OWNER_CODE_KEY="$ABARPAY_OWNER_CODE_KEY" \
    -e ABARPAY_PG_DSN="host=$DB_IP port=5432 dbname=$POSTGRES_DB user=abarpay_runtime password=$ABARPAY_RUNTIME_PASSWORD" \
    -e ABARPAY_PLATFORM_DB=/run/abarpay-lab/platform-auth.db \
    -e ABARPAY_PLATFORM_ADMIN_EMAIL="$ABARPAY_PLATFORM_ADMIN_EMAIL" \
    -e ABARPAY_PLATFORM_ADMIN_PASSWORD="$ABARPAY_PLATFORM_ADMIN_PASSWORD" \
    -e ABARPAY_PLATFORM_ADMIN_NAME="$ABARPAY_PLATFORM_ADMIN_NAME" \
    -e PUBLIC_BASE_URL=http://127.0.0.1:8011 \
    "$IMAGE" \
    python -m uvicorn server.staging:create_staging_app --factory \
      --host 0.0.0.0 --port 8000

  for _ in $(seq 1 60); do
    if curl -fsS "http://127.0.0.1:8011/api/health" >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
  if ! curl -fsS "http://127.0.0.1:8011/api/health"; then
    echo "API failed to become healthy" >&2
    container logs -n 100 "$API" >&2
    exit 1
  fi
  printf '\nQA API: http://127.0.0.1:8011\nMerchant console: http://127.0.0.1:8011/console\n'
  printf 'Abarpay team console: http://127.0.0.1:8011/platform\n'
  printf 'QA staff credentials (ignored file): %s\n' "$ENV_FILE"
  printf 'Private SIMULADO inbox (host only): %s\n' "$LAB_DIR/sms-inbox.json"
}

case "$ACTION" in
  up) up ;;
  down)
    container stop "$API" "$DB" >/dev/null 2>&1 || true
    container rm "$API" "$DB" >/dev/null 2>&1 || true
    echo "Containers removed; PostgreSQL volume and .env.staging retained."
    ;;
  status)
    container list | grep -E 'abarpay-staging|CONTAINER' || true
    curl -fsS "http://127.0.0.1:8011/api/health" || true
    ;;
  logs)
    container logs "$API"
    ;;
  reset)
    if [[ "${ABARPAY_STAGING_RESET:-}" != "YES" ]]; then
      echo "Refused: reset deletes QA data. Run with ABARPAY_STAGING_RESET=YES." >&2
      exit 2
    fi
    container stop "$API" "$DB" >/dev/null 2>&1 || true
    container rm "$API" "$DB" >/dev/null 2>&1 || true
    container volume rm "$VOLUME" >/dev/null 2>&1 || true
    rm -f "$LAB_DIR/sms-inbox.json" "$LAB_DIR/sms-inbox.json.tmp" "$ENV_FILE"
    echo "QA database, generated settings and inbox removed."
    ;;
  *)
    echo "Usage: $0 [up|down|status|logs|reset]" >&2
    exit 2
    ;;
esac
