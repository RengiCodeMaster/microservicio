#!/usr/bin/env bash
set -euo pipefail

PHASE="${1:-after}"
if [[ "$PHASE" != "before" && "$PHASE" != "after" ]]; then
  echo "Uso: $0 [before|after] [target_url]" >&2
  exit 1
fi

if [[ -n "${2:-}" ]]; then
  TARGET_URL="$2"
elif [[ "$PHASE" == "before" ]]; then
  TARGET_URL="http://host.docker.internal:8000"
else
  TARGET_URL="http://host.docker.internal:8080"
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
REPORTS_DIR="${REPO_ROOT}/security/reports"
mkdir -p "${REPORTS_DIR}"

HTML_REPORT="zap_${PHASE}_report.html"
JSON_REPORT="zap_${PHASE}_report.json"

echo "Ejecutando OWASP ZAP API Scan (${PHASE}) contra ${TARGET_URL}..."

docker run --rm \
  --add-host=host.docker.internal:host-gateway \
  -v "${REPO_ROOT}:/zap/wrk:rw" \
  ghcr.io/zaproxy/zaproxy:stable \
  zap-api-scan.py \
  -t "/zap/wrk/openapi.yaml" \
  -f openapi \
  -O "${TARGET_URL}" \
  -r "security/reports/${HTML_REPORT}" \
  -J "security/reports/${JSON_REPORT}" \
  -I

echo "Reportes generados en ${REPORTS_DIR}/${HTML_REPORT} y ${REPORTS_DIR}/${JSON_REPORT}"
