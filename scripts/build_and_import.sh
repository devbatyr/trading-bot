#!/usr/bin/env bash
set -euo pipefail

SERVICES=(
  "api-gateway"
  "signal-generator"
  "signal-tracker"
  "order-executor"
  "telegram-bot"
  "websocket-service"
  "news-filter"
  "selector"
)

REGISTRY="localhost:5000/trading"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

cd "$ROOT_DIR"

echo "=== 1. Building & Pushing Docker Images to Local Registry ==="
for svc in "${SERVICES[@]}"; do
  echo "--- Building and pushing $REGISTRY/$svc:latest ---"
  sg docker -c "docker build -t $REGISTRY/$svc:latest -f services/$svc/Dockerfile ."
  sg docker -c "docker push $REGISTRY/$svc:latest"
done

echo ""
echo "=== 2. Upgrading Helm Release ==="
HELM_EXTRA_ARGS=()
if [ -f "helm/trading-platform/values-local.yaml" ]; then
  HELM_EXTRA_ARGS+=("-f" "helm/trading-platform/values-local.yaml")
fi
helm upgrade trading-platform helm/trading-platform "${HELM_EXTRA_ARGS[@]}" -n trading

echo ""
echo "=== 3. Restarting Deployments in K3s ==="
kubectl rollout restart deployment -n trading

echo ""
echo "=== Done! All images built, pushed, and deployments updated ==="
