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
  dependency fails it. The image holds exactly those locked versions.
- **Always HTTPS.** The box is reached at `https://mafreebox.freebox.fr`, the
  address Free documents for local use, and its certificate is verified against
  the **bundled Freebox root CAs** (`src/freebox_mcp/certs/`). A certificate that
  fails verification stops the call, and nothing falls back to plain HTTP. Only
  `FREEBOX_TRANSPORT=http` gives that up.
- **Which Freebox answers.** Every Freebox holds a certificate for that shared
  name, so it proves that a genuine Freebox answers, not that it is yours. Setting
  `FREEBOX_API_BASE_URL` to your box's own address (the `public_url` that
  `freebox-mcp discover` prints) checks that too.
- **The `app_token` crosses the network once, when you pair.** The box sends it in
  its answer to `freebox-mcp authorize`. Afterwards only
  `HMAC-SHA1(app_token, challenge)` is sent, to open a session. The token is never
  logged. On macOS it is kept in the Keychain; elsewhere, or with
  `FREEBOX_CREDENTIAL_STORE=file`, in `~/.config/freebox-mcp/credentials.json`
  with `0600` permissions. `freebox-mcp migrate-credentials` moves an older file
  to the Keychain and deletes it.
- **Version 0.1.2 and earlier could pair over plain HTTP**, for instance on
  Python 3.13 and later. If you paired with one of them on a network you do not
  trust, remove the app in Freebox OS and run `freebox-mcp authorize` again.
- **Passwords in tool results.** Tool results are read by a language model and end
  up in transcripts, so credential fields such as the Wi-Fi key, and private keys
  in a VPN profile, are hidden unless `FREEBOX_SHOW_SECRETS=1`. A request that
  sends the placeholder back is refused, so it does not replace the real password.
- **Hiding or approving some tools.** The box decodes an identifier before it
  picks the command, so `35/erase` given as a download would reach another one.
  Identifiers that would do that are refused.

## Permissions

The app requests only what you approve on the Freebox. Configuration-changing
tools require the `settings` permission, which you grant in the Freebox OS web UI
(*Paramètres ▸ Gestion des accès ▸ Applications*). Without any permission the app
can still pair, open a session and read what the box leaves open to every app.
