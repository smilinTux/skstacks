#!/bin/bash
# Retire Authentik's first-start admin token (the one AUTHENTIK_BOOTSTRAP_TOKEN created).
#
# Authentik reads AUTHENTIK_BOOTSTRAP_PASSWORD and AUTHENTIK_BOOTSTRAP_TOKEN on the first
# start only. The token it creates is an ordinary row in the database: it does not expire
# and it outlives the variable, so dropping the variable from the service spec
# (sksso.BOOTSTRAP_RETIRED: true) does not revoke it. This script does:
#
#   1. makes sure the automation token "skstacks-automation-api" holds the same key (same
#      work as ensure-api-token.sh), so sksso.api_token keeps working for the other
#      roles' deploys;
#   2. deletes the token object with the identifier "authentik-bootstrap-token".
#
# Run it as root on a node that runs an sksso-<env> worker (or server) task, AFTER you have
# signed in as the admin and BOTH of these hold: sksso.BOOTSTRAP_RETIRED is deployed, and
# you no longer need the first admin password (change it in the Authentik UI). The key
# goes in on stdin and never appears on a command line, in a process environment or in
# the output:
#
#   <print sksso.api_token from the vault> | ssh <node> "sudo bash /path/retire-bootstrap-token.sh <env>"
#
# Idempotent: with no bootstrap token left it says so and changes nothing.
set -euo pipefail

ENV_NAME="${1:?usage: retire-bootstrap-token.sh <env>  (the api token on stdin)}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONTAINER="${SKSSO_CONTAINER:-}"
[ -n "$CONTAINER" ] || CONTAINER=$(docker ps -q --filter "name=sksso-${ENV_NAME}_worker" | head -n1)
[ -n "$CONTAINER" ] || CONTAINER=$(docker ps -q --filter "name=sksso-${ENV_NAME}_server" | head -n1)
if [ -z "$CONTAINER" ]; then
    echo "no sksso-${ENV_NAME} worker/server container on this node; run it where one is" >&2
    exit 2
fi

KEY="$(cat)"
KEY="${KEY%$'\n'}"
if [ "${#KEY}" -lt 32 ]; then
    echo "api_token on stdin is missing or shorter than 32 characters" >&2
    exit 2
fi

# Step 1 (the check for a still-set variable is in step 2, before anything is deleted): the automation token holds the key (its own row), so step 2 cannot lock it out.
printf '%s' "$KEY" | SKSSO_CONTAINER="$CONTAINER" bash "$HERE/ensure-api-token.sh" "$ENV_NAME"

# Step 2: delete the bootstrap token object, only after the automation row is proven.
printf '%s' "$KEY" | docker exec -i "$CONTAINER" ak shell -c '
import os
import sys
from authentik.core.models import Token

# Authentik applies its bootstrap blueprint again on upgrades and recreates the token while the
# variable is still in the container environment: refuse until the services no longer carry it.
if os.environ.get("AUTHENTIK_BOOTSTRAP_TOKEN"):
    raise SystemExit("AUTHENTIK_BOOTSTRAP_TOKEN is still set in this container: deploy sksso.BOOTSTRAP_RETIRED first; the bootstrap token was NOT deleted")
key = sys.stdin.read().strip()
auto = Token.objects.filter(identifier="skstacks-automation-api").first()
if auto is None or auto.key != key:
    raise SystemExit("the automation token does not hold the key; the bootstrap token was NOT deleted")
gone, _ = Token.objects.filter(identifier="authentik-bootstrap-token").delete()
print("bootstrap token:", "deleted" if gone else "already gone")
'
