# freebox-mcp

An MCP server exposing the whole documented Freebox OS local API to any MCP client. Published to PyPI as `freebox-mcp` and to GHCR as `ghcr.io/nelson-proia/freebox-mcp`,
consumed as `uvx freebox-mcp`.

`requires-python >=3.11`. Only `tools/bump.py` changes the package version: inside the Pi's
`regenerate.sh` run when Free's docs change, or by hand to release a change in `src/` (see Release
path). Never edit the number itself and never trust a version quoted in prose. Runtime deps are
deliberately two, `fastmcp` and `httpx`, which both bring the `anyio` used here; the Keychain is
reached through the macOS `security` command for that reason, not a keyring library.
`beautifulsoup4` is pipeline-only and must never become a runtime import.

`uvx` ignores `uv.lock` and installs the newest versions the ranges allow, so a range is a promise to
every user. `fastmcp` moves up one tested minor version at a time: its policy allows breaking changes
in those, and one of them will stop accepting the `httpx` client this server is built on. The Docker
image does come from the lock.

The lock takes only releases that are at least a week old (`exclude-newer`), so that a hijacked one
is found before it gets here. When a security fix cannot wait, let that one package through with
`exclude-newer-package` instead of removing the rule.

## The contract, this is the whole point of the project

Scraper, parser, generator, generated tools. Every stage deterministic, no AI anywhere.

```
tools/scrape.py         dev.freebox.fr docs  ->  tools/cache/html/ + objects.inv
tools/inventory.py      cache                ->  tools/cache/manifest.json
tools/parse.py          cache                ->  tools/cache/ir.json
tools/build_openapi.py  ir.json              ->  spec/freebox-openapi.json
FastMCP.from_openapi()  spec                 ->  the MCP tools, built at runtime
tools/build.py          runs the whole chain (--offline skips the scrape)
tools/compare.py        lists the commands, fields and sections that a new spec lost
scripts/regenerate.sh   build, compare, test, bump, tag, push. Daily systemd timer on the Pi.
```

**Never hand-edit generated output. Never add a per-endpoint special case, whitelist, or post-gen
fixup.** If a tool is wrong then the spec is wrong: fix the scraper, fix the generator, file it
upstream with Free, or accept the limitation and say so. A patch on generated output dies at the
next regeneration and takes the fix's credibility with it. Generic spec-driven processing is fine,
anything endpoint-specific is not.

**Nothing under `src/` is generated.** The generated artifacts are exactly `spec/*.json` and
`tools/cache/`. `src/` holds the transport the generated tools run on (discovery, HMAC session, TLS,
envelope unwrap, hiding passwords by field name) plus the CLI. It stays generic by construction:
`server.py` only picks `RouteMap`s and hands FastMCP an authenticated `httpx.AsyncClient`, then
returns `from_openapi()` output verbatim.

Two gates enforce that, do not weaken either to make a change land:

- `tests/test_server.py::test_tools_are_raw_generated_output`: every exposed tool must be an
  `operationId` from the spec.
- The `spec-drift` CI job rebuilds the spec offline from the committed cache and fails on any diff.

The nightly job releases additions on its own and stops on a loss. Tests run there on pages nobody
has read yet: never assert a total or a name that Free may change, derive it from the pages. When
Free really removed something, commit the rebuilt spec by hand and the next run goes on from there.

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

- CI tests Python 3.11 to 3.14 and ruff targets py311. Syntax that passes on a newer local Python
  can still fail the matrix.
- The certificate the box presents has no Authority Key Identifier, and Python 3.13 made strict
  certificate checks the default. `tls.py` turns only that strictness off. Putting it back breaks
  HTTPS to every box.
- There is no fallback to plain HTTP, on any failure. The one that existed exposed the session token
  for weeks without anyone noticing.
- The box decodes `%2F` and follows `..` before it picks the command (seen on firmware 4.13.7).
  `routes.py` refuses the identifiers that would reach another one, and that is what makes
  `allow_path_slashes` safe to turn on.
- In an address the box reads `1` as yes and ignores `true` without a word.
- `spec/freebox-openapi.json` is 1 MB. Query it with `python3`, never Read it whole.
- `tools/cache/html/` is committed on purpose. `dev.freebox.fr` blocks GitHub runner IPs, so the
  offline rebuild from that cache is the only reproducibility check CI can run.
- `src/freebox_mcp/certs/freebox_rootca.pem` is a public root CA bundle, not a secret. The global
  `Read(//**/*.pem)` deny still blocks reading it.

## Release path

A tag `v*` on `main` publishes to PyPI (OIDC trusted publishing, nothing stored), GHCR (cosign
keyless signature, checked against the pushed digest before the job passes) and GitHub Releases.
The Pi tags on its own when Free's docs change. To release a change in `src/`:

```bash
uv run python -m tools.bump && uv lock    # the version, in pyproject.toml, __init__.py and uv.lock
# merge that to main, wait for green CI on main, then:
git tag vX.Y.Z <the merge commit> && git push origin vX.Y.Z
```

- Tag as soon as CI on `main` is green, before the Pi's next nightly run: that run would release the
  following number first, and tagging the older one afterwards moves the image's `latest` backwards.
- The `Main` ruleset blocks deleting `main` and force-pushing to it. It requires no status checks on
  purpose: the Pi pushes regenerated specs straight to `main`.
- Dependabot PRs that carry only patch updates merge themselves after CI. Minor and major updates
  wait for a review.
- A SHA-pinned action does not pin the binary it downloads: keep `cosign-release:` set.
- v0.1.0 was published unsigned and v0.1.1 carries only a legacy signature. Both stay that way.

## Box specifics

Freebox Server Mini (r1), FTTH, api v16, at `mafreebox.freebox.fr`, 2.4 GHz Wi-Fi only with one AP.
The pairing is in the macOS Keychain (service `freebox-mcp`), and the global
`Read(~/.config/freebox-mcp/**)` deny blocks reading an older file: debug auth from behaviour, not by
opening either. `https://mafreebox.freebox.fr` works from the LAN; the box's local IP address only does
with that name in the certificate check. The box keeps 30 days of history:
`post_rrd` reads it, and needs the `settings` right, unlike `get_rrd`, whose query Free does not
document.
