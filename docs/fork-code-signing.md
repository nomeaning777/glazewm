# Fork code signing (Cloud KMS)

This fork adds `.github/workflows/fork-windows-signed.yaml`, a workflow not
present upstream, which builds `glazewm.exe`, `glazewm-cli.exe` and
`glazewm-watcher.exe` for x64 and arm64 from `main`, signs them with a
Cloud KMS key, and packages them into signed installers. The private key
never leaves Cloud KMS.

[`fork-windows-installer.yaml`](fork-windows-installer.md) still builds
unsigned installers.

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

Jobs that hold the signing permission run on Linux. They install
[Jsign](https://ebourg.github.io/jsign/), pinned by SHA-256, and
`osslsigncode` from the Ubuntu packages. They check the pinned certificate
against the KMS key, sign with Jsign, add an RFC 3161 timestamp, verify the
result with `osslsigncode`, pinned to the certificate, and check that a
modified copy is rejected (`resources/code-signing/sign.sh`). Building,
WiX and the Zebar download happen in Windows jobs without that permission. Files passed between jobs before their final check are kept
for one day only.

### Executables

Each of these jobs runs once for x64 and once for arm64.

1. `build-<arch>` (Windows) builds the three executables, with the
   `ui_access` feature for `glazewm.exe`. It has no signing permission and
   no build cache. The unsigned executables are kept as an artifact for one
   day only, to hand them to the next job.
2. `sign-<arch>` (Linux) exchanges the OIDC token for a short-lived KMS
   access token, then signs and checks the executables as described above.
   It hands them to the next job as `glazewm-<arch>-unverified`.
3. `verify-<arch>-windows` (Windows) checks each executable with
   `Get-AuthenticodeSignature`, with the certificate trusted on the
   disposable runner only, and checks that a modified copy reports
   `HashMismatch`. Only then does it upload `glazewm-<arch>-signed`.

The Windows checks start only after both architectures have been signed.

### Installers

These start only after both `verify-<arch>-windows` jobs have passed, so
the installers only contain executables that passed signing and Windows
verification in the same run.

1. `package-msi` (Windows) builds `installer-x64.msi` and
   `installer-arm64.msi` from the signed executables, with the same WiX
   commands as `resources/scripts/package.ps1`, and checks that each MSI
   contains the signed executables.
2. `sign-msi` (Linux) signs and checks both MSIs.
3. `package-bundle` (Windows) downloads the pinned Zebar MSIs and checks
   their SHA-256 and upstream signature, then builds the universal bundle
   from them and the signed MSIs, and detaches its Burn engine.
4. `sign-engine` (Linux) signs and checks the engine. Burn runs a copy of
   its engine when the bundle starts, so the engine needs its own
   signature, separate from the bundle's.
5. `reattach-engine` (Windows) puts the signed engine back into the bundle.
6. `sign-bundle` (Linux) signs and checks `installer-universal.exe`.
7. `verify-installers-windows` (Windows) checks all three installers with
   `Get-AuthenticodeSignature`, and checks that modified copies report
   `HashMismatch`. It rebuilds the engine from the bundle the same way Burn
   does before running it and checks that signature too. It runs the bundle
   with `/layout` to check that Burn starts from it, and extracts it with
   `wix burn extract` to check that it embeds exactly the signed MSIs and
   the pinned Zebar MSIs. Only then does it upload
   `glazewm-installers-signed`.

## Artifacts

The `glazewm-x64-signed` and `glazewm-arm64-signed` artifacts each contain:

- `glazewm.exe`, `glazewm-cli.exe`, `glazewm-watcher.exe`: the signed
  executables
- `code-signing.cer`: the public certificate (PEM)
- `SHA256SUMS.txt`: SHA-256 of the files above
- `signing-record.txt`: source commit, workflow run, target, KMS key
  version, certificate fingerprints and the SHA-256 of each executable
  (also shown in the run summary)

The `glazewm-installers-signed` artifact contains:

- `installer-x64.msi`, `installer-arm64.msi`: the signed MSI installers
- `installer-universal.exe`: the signed universal bundle, which picks the
  architecture and optionally installs Zebar
- `code-signing.cer`, `SHA256SUMS.txt`: as above
- `signing-record.txt`: source commit, workflow run, KMS key version,
  certificate fingerprints, the SHA-256 of each installer, and the URL and
  SHA-256 of the bundled Zebar MSIs

## Zebar

The bundle includes Zebar's MSIs, which keep their own upstream signature
(GLZR Software). Unlike `resources/scripts/package.ps1`, which takes the
latest Zebar release, this workflow pins the release and SHA-256 in
`ZEBAR_*` so that the bundle signature only ever covers known files. To
update Zebar, change those values in a reviewed pull request.

## The certificate

`resources/code-signing/code-signing.cer` is a self-signed certificate for
the KMS key `windows/cryptoKeyVersions/1` (RSA 3072):

- Subject and issuer: `CN=nomeaning777 Code Signing`
- Basic constraints `CA:FALSE`, key usage `digitalSignature`, extended key
  usage `codeSigning`
- Valid from 2026-11-30 to 2031-11-30. Timestamped signatures stay valid
  after it expires, but the workflow stops signing then.
- File SHA-256 `35e5669e7516a042af7b86b071ef195653001a2b6be005c8429efdbf90b7d872`
- Certificate SHA-256 fingerprint
  `80:68:0A:D0:47:4E:E3:D0:DE:46:A5:5D:7A:0B:76:76:E7:52:38:27:17:8A:40:15:A8:5E:C5:FB:D4:AA:56:C0`

It was issued once with the KMS key itself, in
[run 46561545039](https://github.com/nomeaning777/glazewm/actions/runs/46561545039),
and is kept unchanged. The `.gitattributes` next to it stops Git from
converting its line endings, so the published copy stays byte-identical.
Replacing it means everyone has to trust the new certificate again. The
script that built it, `resources/scripts/code-signing-certificate.py`, is
in commit `fdd93165` if a new certificate is ever needed.

The KMS key is shared by the owner's Windows applications, so they can
all use this certificate.

## Verifying a download

Compare the certificate fingerprint with the one above first; the
certificate shipped next to the executables proves nothing on its own.

On Linux, with `osslsigncode`, for each executable or installer:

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

The signed `glazewm.exe` requests UIAccess. Windows only starts a UIAccess
executable when its signature chains to a root the machine trusts and it is
installed in a secure location such as `C:\Program Files`. Otherwise it
fails with "A referral was returned from the server." The installers put
it in `C:\Program Files\glzr.io\GlazeWM`, which meets the location
requirement. This workflow does not test launching the signed exe.

Trusting this self-signed certificate is a decision for each machine's
owner. It trusts everything signed with the shared key, not just GlazeWM.
