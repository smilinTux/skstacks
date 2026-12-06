#!/usr/bin/env bash
#
# pqc-tls-check.sh: report the TLS 1.3 key-exchange group each endpoint
# negotiates, and fail unless every one is a post-quantum hybrid.
#
# This is the self-report behind the TLS claim in docs/PQC.md: it shows the
# group a real handshake used, instead of trusting the configuration. It offers
# X25519MLKEM768, SecP256r1MLKEM768, X25519 and P-256, the way a current browser
# does, so a server that prefers or only supports classical groups shows up as
# "classical".
#
# Usage: scripts/pqc-tls-check.sh host[:port][=sni] ...
#   host            port 443, SNI = host
#   host:8443       another port
#   addr:443=name   connect to addr (an origin behind a CDN) presenting SNI name
#
# Needs OpenSSL 3.5 or newer (ML-KEM support). Point $OPENSSL at another
# binary if the system one is older, for example a wrapper that runs
# `docker run --rm -i alpine:3.22 sh -c 'apk add -q openssl; openssl "$@"'`.
#
# Exit codes: 0 every endpoint negotiated a hybrid group, 1 at least one did
# not (classical or no handshake), 2 usage or tool error.
set -u

OPENSSL="${OPENSSL:-openssl}"
GROUPS_OFFERED="X25519MLKEM768:SecP256r1MLKEM768:X25519:P-256"
TIMEOUT="${PQC_TLS_TIMEOUT:-10}"

if [ "$#" -eq 0 ]; then
    echo "usage: $0 host[:port][=sni] ..." >&2
    exit 2
fi

ver="$("$OPENSSL" version 2>/dev/null)" || { echo "error: cannot run $OPENSSL" >&2; exit 2; }
num="$(printf '%s\n' "$ver" | sed -nE 's/^OpenSSL ([0-9]+)\.([0-9]+).*/\1 \2/p')"
read -r major minor <<<"${num:-0 0}"
if [ "$major" -lt 3 ] || { [ "$major" -eq 3 ] && [ "$minor" -lt 5 ]; }; then
    echo "error: $ver cannot offer ML-KEM; need OpenSSL 3.5 or newer (set \$OPENSSL)" >&2
    exit 2
fi

rc=0
for target in "$@"; do
    sni="${target#*=}"
    hostport="${target%%=*}"
    [ "$sni" = "$target" ] && sni=""
    host="${hostport%%:*}"
    port="${hostport#*:}"
    [ "$port" = "$hostport" ] && port=443
    label="$host:$port"
    [ -n "$sni" ] && label="$label (sni $sni)"

    out="$(timeout "$TIMEOUT" "$OPENSSL" s_client -connect "$host:$port" -servername "${sni:-$host}" \
        -groups "$GROUPS_OFFERED" </dev/null 2>/dev/null)"
    group="$(printf '%s\n' "$out" | sed -nE 's/^Negotiated TLS1\.3 group: (.+)$/\1/p' | head -n1)"

    if [ -z "$group" ]; then
        printf '%s  -  no-handshake\n' "$label"
        rc=1
    elif printf '%s' "$group" | grep -qi 'mlkem'; then
        printf '%s  %s  hybrid-pq\n' "$label" "$group"
    else
        printf '%s  %s  classical\n' "$label" "$group"
        rc=1
    fi
done
exit "$rc"
