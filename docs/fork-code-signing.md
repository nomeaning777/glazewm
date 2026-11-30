# Fork code signing (Cloud KMS)

This fork adds `.github/workflows/fork-windows-signed.yaml`, a workflow not
present upstream, which builds `glazewm.exe` (x64) from `main` and signs it
with a Cloud KMS key. The private key never leaves Cloud KMS.

Only the x64 `glazewm.exe` is signed so far. The arm64 build,
`glazewm-cli.exe`, `glazewm-watcher.exe` and the installers from
[`fork-windows-installer.yaml`](fork-windows-installer.md) stay unsigned.

## Triggering the build

Go to **Actions → Fork Windows signed build (Cloud KMS) → Run workflow**,
pick `main` and optionally set `version_number` (defaults to `0.0.0`).

Equivalent via the CLI: `gh workflow run fork-windows-signed.yaml --ref main -f version_number=1.2.3`.

The workflow always builds and signs the commit it was dispatched on; no
input selects what to sign. It refuses any ref other than `main`, and the
signing service account only accepts OIDC tokens whose subject is this
repository's `main`. Do not add `environment:` to the jobs or dispatch the
workflow on a tag: the subject changes and authentication fails.

## Jobs

1. `build-x64` (Windows) builds `glazewm.exe` with the `ui_access` feature.
   It has no signing permission and no build cache. The unsigned exe is
   kept as an artifact for one day only, to hand it to the next job.
2. `sign-x64` (Linux) exchanges the OIDC token for a short-lived KMS access
   token, derives the certificate (see below), signs with
   [Jsign](https://ebourg.github.io/jsign/) and adds an RFC 3161 timestamp.
   It then verifies the result with `osslsigncode`, pinned to the
   certificate, and checks that a modified copy is rejected. Only then does
   it hand the files to the next job as `glazewm-x64-unverified`, kept for
   one day.
3. `verify-x64-windows` (Windows) checks them with
   `Get-AuthenticodeSignature`, with the certificate trusted on the
   disposable runner only, and checks that a modified copy reports
   `HashMismatch`. Only then does it upload `glazewm-x64-signed`.

A run that fails at any step leaves no `glazewm-x64-signed` artifact.

## Artifact

The `glazewm-x64-signed` artifact contains:

- `glazewm.exe`: the signed executable
- `code-signing.cer`: the public certificate (PEM)
- `SHA256SUMS.txt`: SHA-256 of the two files above
- `signing-record.txt`: source commit, workflow run, KMS key version,
  certificate fingerprints and the exe's SHA-256 (also shown in the run
  summary)

## The certificate

`resources/scripts/code-signing-certificate.py` builds a self-signed
certificate for the KMS key `windows/cryptoKeyVersions/1` (RSA 3072):

- Subject and issuer: `CN=nomeaning777 Code Signing`
- Basic constraints `CA:FALSE`, key usage `digitalSignature`, extended key
  usage `codeSigning`
- Valid from 2026-11-30 to 2031-11-30. Timestamped signatures stay valid
  after it expires.

Every field comes from constants in the script and the KMS public key, and
the KMS signature (RSASSA-PKCS1-v1_5) is deterministic, so each run
reproduces a byte-identical certificate with the same thumbprint. Changing
a constant issues a different certificate, which everyone has to trust
again. The workflow checks the certificate's self-signature, which only
verifies when the KMS key matches the embedded public key.

The KMS key is shared by the owner's Windows applications, so they can
all use this certificate.

## Verifying a download

Compare the certificate fingerprint with one recorded outside the
artifact first; the certificate shipped next to the exe proves nothing on
its own.

On Linux, with `osslsigncode`:

```sh
osslsigncode verify -CAfile code-signing.cer \
  -TSA-CAfile /etc/ssl/certs/ca-certificates.crt \
  -require-leaf-hash sha256:<signer_certificate_sha256 without colons> \
  -in glazewm.exe
```

On Windows, without trusting the certificate, `Get-AuthenticodeSignature
glazewm.exe` reports `UnknownError` because the root is not trusted, and
its `SignerCertificate.Thumbprint` equals `signer_certificate_sha1`. A
`HashMismatch` status means the file was modified.

## UIAccess

The signed build requests UIAccess. Windows only starts a UIAccess
executable when its signature chains to a root the machine trusts and it is
installed in a secure location such as `C:\Program Files`. Otherwise it
fails with "A referral was returned from the server." This workflow does
not test launching the signed exe.

Trusting this self-signed certificate is a decision for each machine's
owner. It trusts everything signed with the shared key, not just GlazeWM.
