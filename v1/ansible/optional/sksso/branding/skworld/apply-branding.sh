#!/bin/bash
# Apply the SKWorld brand to a running Authentik (idempotent).
# Usage: apply-branding.sh [stack]   (default sksso-prod)
# Run on the swarm node that hosts the <stack>_server container. Files were put
# in place by the role (media/public/skworld, custom-templates). apply_branding.py
# sets the brand, the recovery flow and the "Forgot password?" link; then
# apply-email-branding points every email at the shared SKWorld templates
# (subjects in email.yml). No secrets here.
set -euo pipefail
STACK="${1:-sksso-prod}"
C=$(docker ps -q -f "name=${STACK}_server" | head -1)
[ -n "$C" ] || { echo "no ${STACK}_server container on this node" >&2; exit 1; }
# The media dir is mounted at /data/media from Authentik 2025.12, at /media before.
M=$(docker exec "$C" sh -c 'if [ -f /data/media/public/skworld/apply_branding.py ]; then echo /data/media; else echo /media; fi')
docker exec -e SKWORLD_BRAND_TITLE="${SKWORLD_BRAND_TITLE:-SKWorld}" \
  -e SKWORLD_FLOW_TITLE="${SKWORLD_FLOW_TITLE:-Welcome to the Kingdom}" -e SKSSO_MEDIA_DIR="$M" "$C" \
  sh -c "ak shell < $M/public/skworld/apply_branding.py" 2>&1 | grep -E '^(brand|flow|stage|missing|Traceback|[A-Za-z]*Error)' || true
"$(dirname "$0")/apply-email-branding" skworld "$STACK"
