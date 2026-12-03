#!/usr/bin/env bash
# Creates what the deployment needs before its first start. Never overwrites anything that exists:
#   secrets/django_secret_key   random, 64 characters
#   secrets/postgres_password   random, 40 characters (used when the database volume is first created)
#   certs/cert.pem, key.pem     a self-signed certificate for localhost, unless you put your own there
# Requires bash and openssl.
set -euo pipefail
cd "$(dirname "$0")"

random() { openssl rand -base64 96 | tr -dc 'A-Za-z0-9' | head -c "$1"; }

umask 077
mkdir -p secrets certs
chmod 700 secrets certs # other users of this machine cannot read anything inside

for spec in django_secret_key:64 postgres_password:40; do
  name=${spec%%:*} length=${spec##*:}
  if [ -s "secrets/$name" ]; then
    echo "secrets/$name exists; kept"
  else
    random "$length" > "secrets/$name"
    echo "secrets/$name created"
  fi
  # Readable inside the containers, which run as their own users; the 700 directory protects them here.
  chmod 644 "secrets/$name"
done

if [ -s certs/cert.pem ] && [ -s certs/key.pem ]; then
  echo "certs/cert.pem exists; kept"
else
  openssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 825 \
    -subj "/CN=localhost" \
    -addext "subjectAltName=DNS:localhost,IP:127.0.0.1" \
    -addext "keyUsage=digitalSignature,keyEncipherment" \
    -addext "extendedKeyUsage=serverAuth" \
    -keyout certs/key.pem -out certs/cert.pem 2>/dev/null
  echo "certs/cert.pem created (self-signed for localhost; browsers will ask you to accept it once)"
fi
chmod 644 certs/cert.pem
chmod 600 certs/key.pem
