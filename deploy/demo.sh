#!/usr/bin/env bash
# One command for a local demonstration: secrets and certificate, build, start, synthetic demo data.
# Prints the address and the demo accounts; they are also saved in secrets/demo-accounts.txt.
# Requires Docker with Compose v2, bash and openssl. Run it again at any time: existing data is kept.
set -euo pipefail
cd "$(dirname "$0")"

./init.sh
echo "Building and starting (the first build takes a few minutes)…"
docker compose up -d --build --wait --wait-timeout 600

out=$(mktemp)
trap 'rm -f "$out"' EXIT
docker compose --profile demo run --rm --no-TTY seed | tee "$out"
if grep -q "^  ROLE" "$out"; then
  (umask 077 && cp "$out" secrets/demo-accounts.txt)
  echo "Saved to deploy/secrets/demo-accounts.txt."
elif [ -s secrets/demo-accounts.txt ]; then
  echo
  cat secrets/demo-accounts.txt
fi

port=$(docker compose port web 443 | sed 's/.*://')
echo
echo "Open https://localhost:${port}/ and sign in with one of the accounts above (Projects → Riverside Clinic)."
echo "The certificate is self-signed: accept the browser's warning once."
echo "Stop: docker compose down   ·   Remove all data: docker compose down -v"
