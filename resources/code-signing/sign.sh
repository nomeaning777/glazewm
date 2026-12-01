#!/usr/bin/env bash
# Signs files with the Cloud KMS key and verifies the result.
#
# Usage: resources/code-signing/sign.sh FILE...
#
# Jsign does not check that the certificate belongs to the key, so the
# pinned certificate is compared with the KMS public key first. Each signed
# file is then verified with osslsigncode, which is independent of Jsign and
# pinned to the certificate, and a modified copy must be rejected.
#
# Expects `ACCESS_TOKEN`, `KMS_KEY_RING`, `KMS_KEY_VERSION`, `CERTIFICATE`,
# `TIMESTAMP_URL` and `JSIGN_JAR` in the environment.
set -euo pipefail

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# Passes the token through a file descriptor instead of argv.
curl --silent --show-error --fail-with-body \
  --header @<(printf 'Authorization: Bearer %s\n' "$ACCESS_TOKEN") \
  "https://cloudkms.googleapis.com/v1/$KMS_KEY_RING/cryptoKeys/$KMS_KEY_VERSION/publicKey" \
  > "$work/public-key.json"
jq --exit-status '.algorithm == "RSA_SIGN_PKCS1_3072_SHA256"' "$work/public-key.json"
jq --raw-output .pem "$work/public-key.json" \
  | openssl pkey -pubin -outform DER -out "$work/kms-public-key.der"
openssl x509 -in "$CERTIFICATE" -noout -pubkey \
  | openssl pkey -pubin -outform DER -out "$work/certificate-public-key.der"
if ! cmp --silent "$work/kms-public-key.der" "$work/certificate-public-key.der"; then
  echo "::error::$CERTIFICATE does not match the public key of $KMS_KEY_VERSION."
  exit 1
fi

# Also fails once the certificate has expired.
openssl verify -check_ss_sig -x509_strict -CAfile "$CERTIFICATE" "$CERTIFICATE"
openssl x509 -in "$CERTIFICATE" -noout -subject -serial -dates -fingerprint -sha256

java -jar "$JSIGN_JAR" \
  --storetype GOOGLECLOUD \
  --keystore "$KMS_KEY_RING" \
  --storepass env:ACCESS_TOKEN \
  --alias "$KMS_KEY_VERSION" \
  --certfile "$CERTIFICATE" \
  --tsaurl "$TIMESTAMP_URL" \
  --tsmode RFC3161 \
  "$@"

fingerprint="$(openssl x509 -in "$CERTIFICATE" -noout -fingerprint -sha256 | cut -d= -f2 | tr -d :)"
verify() {
  osslsigncode verify \
    -CAfile "$CERTIFICATE" \
    -TSA-CAfile /etc/ssl/certs/ca-certificates.crt \
    -require-leaf-hash "sha256:$fingerprint" \
    -in "$1"
}

for file in "$@"; do
  verify "$file"

  tampered="$work/tampered-$(basename "$file")"
  cp "$file" "$tampered"
  python3 - "$tampered" <<'EOF'
import sys

path = sys.argv[1]
data = bytearray(open(path, "rb").read())
if path.endswith(".msi"):
  # An MSI signature covers its streams rather than the raw file, so
  # modify the embedded cabinet.
  offset = data.find(b"MSCF")
  if offset < 0:
    sys.exit(f"No embedded cabinet in {path}")
  offset += 64
else:
  # The Authenticode hash of a PE file covers the middle of the file.
  offset = len(data) // 2
data[offset] ^= 0xFF
open(path, "wb").write(data)
EOF
  if verify "$tampered" > "$work/tampered.log" 2>&1; then
    echo "::error::osslsigncode accepted a modified $(basename "$file")."
    exit 1
  fi
  grep --quiet MISMATCH "$work/tampered.log"
done
