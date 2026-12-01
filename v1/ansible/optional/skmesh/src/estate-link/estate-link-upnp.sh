#!/bin/sh
# Renew the UPnP mapping WAN:$PORT/udp -> this host for an estate link (listening side only,
# when the site has no static port forward). Run unprivileged from a timer (as root behind a
# host firewall, SSDP discovery often gets no answer). `upnpc -l` listings are partial, so
# the result line of `upnpc -a` is the check.
PORT=${PORT:-51830}
LAN=$(ip -4 -o route get 1.1.1.1 | sed -n "s/.* src \([0-9.]*\).*/\1/p")
OUT=$(upnpc -e "estate-link-$PORT" -a "$LAN" "$PORT" "$PORT" UDP 7200 2>&1)
if echo "$OUT" | grep -q "is redirected to internal $LAN:$PORT"; then
  logger -t estate-link-upnp "renewed $PORT/udp -> $LAN (7200 s)"
else
  logger -t estate-link-upnp "FAILED to renew $PORT/udp -> $LAN: $(echo "$OUT" | grep -vE "^(upnpc :| \(c\)|Go to|for more)" | head -2 | tr "\n" " ")"; exit 1
fi
