# Security Policy

## Reporting a vulnerability

Please report security issues privately via GitHub's **"Report a vulnerability"**
(Security ▸ Advisories) on this repository. Do not open a public issue for
suspected vulnerabilities.

## Threat model & design

This server talks to a Freebox on your local network and holds credentials that
grant access to it. Security choices:

- **No long-lived secrets in CI.** Publishing uses OIDC: PyPI **Trusted
  Publishing** and GHCR via the ephemeral `GITHUB_TOKEN`. Nothing to leak.
- **Supply chain.** All GitHub Actions are pinned to full commit SHAs; release
  artifacts and the container image carry **SLSA build-provenance attestations**;
  the image is **cosign keyless-signed**, and the release fails if that signature
  does not verify. CodeQL runs in CI, and a known vulnerability in a locked
  dependency fails it.
- **The `app_token` never transits the network.** Only `HMAC-SHA1(app_token,
  challenge)` is sent when opening a session. The token is never logged. On macOS
  it is kept in the Keychain; elsewhere, or with `FREEBOX_CREDENTIAL_STORE=file`,
  in `~/.config/freebox-mcp/credentials.json` with `0600` permissions.
  `freebox-mcp migrate-credentials` moves an older file to the Keychain and
  deletes it.
- **TLS.** When the box is reachable over HTTPS, the certificate is verified
  against the **bundled Freebox root CAs** (`src/freebox_mcp/certs/`). A
  certificate that fails verification stops the call: the server never moves to
  plain HTTP because of it.
- **LAN HTTP fallback.** If the box offers no HTTPS, the session token transits
  your local network in cleartext (the app_token still does not). The server logs
  a warning. For TLS, enable remote HTTPS access on the box or set
  `FREEBOX_API_BASE_URL` to an HTTPS endpoint.
- **Passwords in tool results.** Tool results are read by a language model and end
  up in transcripts, so credential fields such as the Wi-Fi key are hidden unless
  `FREEBOX_SHOW_SECRETS=1`. A request that sends a hidden value back is refused,
  so it can never replace the real password.

## Permissions

The app requests only what you approve on the Freebox. Configuration-changing
tools require the `settings` permission, which you grant in the Freebox OS web UI
(*Paramètres ▸ Gestion des accès ▸ Applications*). Granting nothing still allows
read-only discovery and the lifecycle tools.
