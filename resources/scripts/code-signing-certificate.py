#!/usr/bin/env python3
"""Builds the self-signed code signing certificate for the Cloud KMS key.

The private key never leaves Cloud KMS, so the certificate is built in two
steps around a single KMS signing call:

  1. `tbs` encodes the to-be-signed certificate for the KMS public key.
  2. The caller signs SHA-256 of that DER with the KMS key
     (`RSA_SIGN_PKCS1_3072_SHA256`).
  3. `assemble` combines both into the final PEM certificate.

Every field is derived from the constants below and the public key, and
RSASSA-PKCS1-v1_5 signatures are deterministic, so the same key always
yields a byte-identical certificate. Changing any constant issues a
different certificate that users would have to trust again.

Only the Python standard library is used, so this script adds no
third-party code to the job that holds signing credentials.
"""

import argparse
import base64
import datetime
import hashlib
import sys
from pathlib import Path

SUBJECT_COMMON_NAME = "nomeaning777 Code Signing"
NOT_BEFORE = datetime.datetime(2026, 11, 30, tzinfo=datetime.timezone.utc)
NOT_AFTER = datetime.datetime(2031, 11, 30, tzinfo=datetime.timezone.utc)
RSA_MODULUS_BYTES = 3072 // 8

OID_RSA_ENCRYPTION = "1.2.840.113549.1.1.1"
OID_SHA256_WITH_RSA = "1.2.840.113549.1.1.11"
OID_COMMON_NAME = "2.5.4.3"
OID_SUBJECT_KEY_IDENTIFIER = "2.5.29.14"
OID_KEY_USAGE = "2.5.29.15"
OID_BASIC_CONSTRAINTS = "2.5.29.19"
OID_AUTHORITY_KEY_IDENTIFIER = "2.5.29.35"
OID_EXTENDED_KEY_USAGE = "2.5.29.37"
OID_CODE_SIGNING = "1.3.6.1.5.5.7.3.3"


def der(tag: int, content: bytes) -> bytes:
  """Encodes a single DER TLV with a one-byte tag."""
  length = len(content)
  if length < 0x80:
    return bytes([tag, length]) + content

  length_bytes = length.to_bytes((length.bit_length() + 7) // 8, "big")
  return bytes([tag, 0x80 | len(length_bytes)]) + length_bytes + content


def der_sequence(*items: bytes) -> bytes:
  """Encodes a DER SEQUENCE of already encoded items."""
  return der(0x30, b"".join(items))


def der_integer(value: int) -> bytes:
  """Encodes a non-negative DER INTEGER."""
  if value < 0:
    raise ValueError("negative integers are not supported")

  return der(0x02, value.to_bytes(value.bit_length() // 8 + 1, "big"))


def der_oid(dotted: str) -> bytes:
  """Encodes a DER OBJECT IDENTIFIER from its dotted form."""
  arcs = [int(arc) for arc in dotted.split(".")]
  encoded = bytearray([40 * arcs[0] + arcs[1]])
  for arc in arcs[2:]:
    chunk = [arc & 0x7F]
    arc >>= 7
    while arc:
      chunk.append(0x80 | (arc & 0x7F))
      arc >>= 7
    encoded.extend(reversed(chunk))

  return der(0x06, bytes(encoded))


def der_utc_time(value: datetime.datetime) -> bytes:
  """Encodes a DER UTCTime (RFC 5280 requires it for years before 2050)."""
  if not 1950 <= value.year < 2050:
    raise ValueError("UTCTime only covers 1950 to 2049")

  return der(0x17, value.strftime("%y%m%d%H%M%SZ").encode("ascii"))


def der_extension(oid: str, critical: bool, value: bytes) -> bytes:
  """Encodes an X.509 `Extension` with a DER-encoded value."""
  # DEFAULT FALSE must be omitted in DER.
  critical_field = der(0x01, b"\xff") if critical else b""
  return der_sequence(der_oid(oid), critical_field, der(0x04, value))


def read_tlv(data: bytes, offset: int) -> tuple[int, bytes, int]:
  """Reads one DER TLV and returns its tag, content and end offset."""
  tag = data[offset]
  length = data[offset + 1]
  offset += 2
  if length & 0x80:
    length_size = length & 0x7F
    if length_size == 0:
      raise ValueError("indefinite lengths are not DER")
    length = int.from_bytes(data[offset : offset + length_size], "big")
    offset += length_size

  end = offset + length
  if end > len(data):
    raise ValueError("truncated DER value")

  return tag, data[offset:end], end


def parse_rsa_public_key(pem: str) -> bytes:
  """Returns the DER `SubjectPublicKeyInfo` of an RSA-3072 PEM public key."""
  lines = pem.strip().splitlines()
  if lines[0] != "-----BEGIN PUBLIC KEY-----" or lines[-1] != "-----END PUBLIC KEY-----":
    raise ValueError("expected a PEM encoded SubjectPublicKeyInfo")

  spki = base64.b64decode("".join(lines[1:-1]), validate=True)
  tag, content, end = read_tlv(spki, 0)
  if tag != 0x30 or end != len(spki):
    raise ValueError("malformed SubjectPublicKeyInfo")

  rsa_algorithm = der_sequence(der_oid(OID_RSA_ENCRYPTION), der(0x05, b""))
  if not content.startswith(rsa_algorithm):
    raise ValueError("public key is not an RSA key")

  tag, bits, end = read_tlv(content, len(rsa_algorithm))
  if tag != 0x03 or end != len(content) or bits[0] != 0:
    raise ValueError("malformed subjectPublicKey")

  _, rsa_key, _ = read_tlv(bits[1:], 0)
  _, modulus, _ = read_tlv(rsa_key, 0)
  if len(modulus.lstrip(b"\x00")) != RSA_MODULUS_BYTES:
    raise ValueError(f"expected a {RSA_MODULUS_BYTES * 8}-bit RSA key")

  return spki


def build_tbs_certificate(spki: bytes) -> bytes:
  """Builds the DER `TBSCertificate` for the given public key."""
  _, content, _ = read_tlv(spki, 0)
  _, _, algorithm_end = read_tlv(content, 0)
  _, public_key_bits, _ = read_tlv(content, algorithm_end)

  # RFC 5280 section 4.2.1.2 method (1): SHA-1 of the subjectPublicKey bits.
  key_id = hashlib.sha1(public_key_bits[1:]).digest()

  # A positive 127-bit serial derived from the key, so a certificate for a
  # different key never reuses the serial under the same issuer name.
  serial = int.from_bytes(hashlib.sha256(spki).digest()[:16], "big") >> 1

  name = der_sequence(
    der(
      0x31,
      der_sequence(
        der_oid(OID_COMMON_NAME),
        der(0x0C, SUBJECT_COMMON_NAME.encode("utf-8")),
      ),
    )
  )
  signature_algorithm = der_sequence(der_oid(OID_SHA256_WITH_RSA), der(0x05, b""))

  extensions = der_sequence(
    # cA defaults to FALSE, so an empty sequence means "not a CA".
    der_extension(OID_BASIC_CONSTRAINTS, True, der_sequence()),
    # digitalSignature only (bit 0).
    der_extension(OID_KEY_USAGE, True, der(0x03, b"\x07\x80")),
    der_extension(OID_EXTENDED_KEY_USAGE, False, der_sequence(der_oid(OID_CODE_SIGNING))),
    der_extension(OID_SUBJECT_KEY_IDENTIFIER, False, der(0x04, key_id)),
    der_extension(OID_AUTHORITY_KEY_IDENTIFIER, False, der_sequence(der(0x80, key_id))),
  )

  return der_sequence(
    der(0xA0, der_integer(2)),  # Version v3.
    der_integer(serial),
    signature_algorithm,
    name,  # Issuer.
    der_sequence(der_utc_time(NOT_BEFORE), der_utc_time(NOT_AFTER)),
    name,  # Subject.
    spki,
    der(0xA3, extensions),
  )


def assemble_certificate(tbs: bytes, signature: bytes) -> bytes:
  """Combines a `TBSCertificate` and its signature into a DER certificate."""
  if len(signature) != RSA_MODULUS_BYTES:
    raise ValueError(f"expected a {RSA_MODULUS_BYTES}-byte RSA signature")

  signature_algorithm = der_sequence(der_oid(OID_SHA256_WITH_RSA), der(0x05, b""))
  return der_sequence(tbs, signature_algorithm, der(0x03, b"\x00" + signature))


def to_pem(certificate: bytes) -> str:
  """Encodes a DER certificate as PEM."""
  body = base64.b64encode(certificate).decode("ascii")
  lines = [body[i : i + 64] for i in range(0, len(body), 64)]
  return "\n".join(["-----BEGIN CERTIFICATE-----", *lines, "-----END CERTIFICATE-----", ""])


def main() -> int:
  """Runs the `tbs` or `assemble` subcommand."""
  parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  subcommands = parser.add_subparsers(dest="command", required=True)

  tbs_parser = subcommands.add_parser("tbs", help="encode the to-be-signed certificate")
  tbs_parser.add_argument("--public-key", type=Path, required=True, help="PEM public key")
  tbs_parser.add_argument("--output", type=Path, required=True, help="DER output path")

  assemble_parser = subcommands.add_parser("assemble", help="attach the signature")
  assemble_parser.add_argument("--tbs", type=Path, required=True, help="DER from `tbs`")
  assemble_parser.add_argument("--signature", type=Path, required=True, help="raw signature")
  assemble_parser.add_argument("--output", type=Path, required=True, help="PEM output path")

  args = parser.parse_args()
  if args.command == "tbs":
    spki = parse_rsa_public_key(args.public_key.read_text(encoding="ascii"))
    args.output.write_bytes(build_tbs_certificate(spki))
  else:
    certificate = assemble_certificate(args.tbs.read_bytes(), args.signature.read_bytes())
    args.output.write_text(to_pem(certificate), encoding="ascii")

  return 0


if __name__ == "__main__":
  sys.exit(main())
