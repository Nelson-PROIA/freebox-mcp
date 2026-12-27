# freebox-mcp

An MCP server exposing the whole Freebox OS local API (232 operations across 29 sections) to any
MCP client. Published to PyPI as `freebox-mcp` and to GHCR as `ghcr.io/nelson-proia/freebox-mcp`,
consumed as `uvx freebox-mcp`.

`requires-python >=3.11`. The package version in `pyproject.toml` is bumped by `tools/bump.py`
inside the Pi's `regenerate.sh` run, so never hand-bump it and never trust a version quoted in
prose. Runtime deps are deliberately two: `fastmcp` (3.4.2 installed, pulls `mcp` 1.28.0) and
`httpx` (0.28.1). `beautifulsoup4` is pipeline-only and must never become a runtime import.

## The contract, this is the whole point of the project

Scraper, parser, generator, generated tools. Every stage deterministic, no AI anywhere.

```
tools/scrape.py         dev.freebox.fr docs  ->  tools/cache/html/ + objects.inv
tools/inventory.py      cache                ->  tools/cache/manifest.json
tools/parse.py          cache                ->  tools/cache/ir.json
tools/build_openapi.py  ir.json              ->  spec/freebox-openapi.json
FastMCP.from_openapi()  spec                 ->  the MCP tools, built at runtime
tools/build.py          runs the whole chain (--offline skips the scrape)
scripts/regenerate.sh   build, test, bump, tag, push. Cron on the Pi.
```

**Never hand-edit generated output. Never add a per-endpoint special case, whitelist, or post-gen
fixup.** If a tool is wrong then the spec is wrong: fix the scraper, fix the generator, file it
upstream with Free, or accept the limitation and say so. A patch on generated output dies at the
next regeneration and takes the fix's credibility with it. Generic spec-driven processing is fine,
anything endpoint-specific is not.

**Nothing under `src/` is generated.** Every file in `src/freebox_mcp/` is hand-written, including
`client.py`, whose docstring misleadingly calls itself "the generated client". The generated
artifacts are exactly `spec/*.json` and `tools/cache/`. `src/` holds the transport the generated
tools run on (discovery, HMAC session, TLS, envelope unwrap) plus the CLI. It stays generic by
construction: `server.py` only picks `RouteMap`s and hands FastMCP an authenticated
`httpx.AsyncClient`, then returns `from_openapi()` output verbatim.

Two gates enforce that, do not weaken either to make a change land:

- `tests/test_server.py::test_tools_are_raw_generated_output`: every exposed tool must be an
  `operationId` from the spec.
- The `spec-drift` CI job rebuilds the spec offline from the committed cache and fails on any diff.

## Commands

```bash
uv sync --group dev
uv run pytest -q                                   # hermetic, no network
uv run ruff check . && uv run ruff format --check .
uv run python -m tools.build --offline             # rebuild the spec from the committed cache
uv build
FREEBOX_TEST=1 uv run pytest -m live               # opt-in, needs an authorized box
```

## Traps

- The local `.venv` runs Python 3.14 while CI tests 3.11, 3.12 and 3.13 and ruff targets py311.
  Syntax that passes here can still fail the matrix.
- `spec/freebox-openapi.json` is 1 MB. Query it with `python3`, never Read it whole.
- `tools/cache/html/` is committed on purpose. `dev.freebox.fr` blocks GitHub runner IPs, so the
  offline rebuild from that cache is the only reproducibility check CI can run.
- `src/freebox_mcp/certs/freebox_rootca.pem` is a public root CA bundle, not a secret. The global
  `Read(//**/*.pem)` deny still blocks reading it.

## Release path, audit before touching it

Publishing uses OIDC trusted publishing (no stored credentials), cosign signing and SLSA
provenance. Known live defects, re-verified 2026-08-09, fix before the next release:

- **`main` has no branch protection.** `gh api .../branches/main/protection` returns 404, and the
  ruleset named `Main` exists with the right rules but sits at `enforcement: disabled`. Those rules
  (`deletion`, `non_fast_forward`) do not require status checks, so enabling them will not block the
  Pi's regeneration push. That tradeoff was a false one.
- **Dependabot auto-merges anything green**, including semver-major, with zero review, and
  `dependabot.yml` groups both ecosystems with `patterns: ["*"]`. PR #2 carried 12 majors in one
  merge. Gate on `dependabot/fetch-metadata`, auto-merge patch only, resolve the PR by
  `workflow_run.head_sha` rather than `head_branch`.
- **A SHA-pinned action does not pin the binary it downloads.** `cosign-installer` was pinned while
  the cosign binary moved v2 to v3, which changed the signature format. Pin `cosign-release:`.
- **v0.1.0 is published unsigned.** `latest`/v0.1.2 are signed via the OCI referrers fallback tag,
  v0.1.1 via the legacy `.sig` tag, so a cosign v2 client cannot verify the current image.
- **No post-publish verification.** Add a `cosign verify` gate against the pushed digest so a missing
  signature fails the job instead of reporting green.
- `pip-audit` runs with `continue-on-error: true` in `ci.yml`, which makes it decoration.

## Box specifics

Freebox Server Mini (r1), FTTH, api v16, at `mafreebox.freebox.fr`. Credentials live at
`~/.config/freebox-mcp/credentials.json` (0600), are not in this repo, and the global
`Read(~/.config/freebox-mcp/**)` deny blocks reading them: debug auth from behaviour, not by
opening the file. All permissions including
`settings` and `parental` are granted. The box is 2.4 GHz-only with one AP and exposes no
switch-port stats. `/rrd/` is in the spec and does surface as `get_rrd` / `post_rrd`, contradicting
an earlier note that said otherwise; whether this box returns usable time series is untested.
Remote-access HTTPS on port 55688 is refused from the LAN, so the server uses LAN HTTP by default.
