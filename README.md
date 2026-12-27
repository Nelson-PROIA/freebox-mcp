# freebox-mcp

A **spec-driven** [Model Context Protocol](https://modelcontextprotocol.io) server for the
**Freebox OS API** — exposing the *entire* local API of your Freebox Server to any MCP client
(Claude, etc.) as ready-to-call tools.

Every tool is generated from an **OpenAPI 3.1** document that is itself **auto-generated from the
official Freebox documentation** (<https://dev.freebox.fr/sdk/os/>). When Free ships a new API
version, a scheduled job on a France-reachable host regenerates the spec; on a change it ships a
release automatically — **no hand-written tool code to maintain**.

### Three bricks, one contract

```
  ┌── 1. SCRAPER ──┐   ┌──── 2. GENERATOR ────┐   ┌─── 3. GENERATED CLIENT ───┐
  official docs  ─►   tools/cache  ─────────►   spec/freebox-openapi.json ─►  FastMCP.from_openapi() ─► MCP tools
  (dev.freebox.fr)    (html + objects.inv)      (pure Python — no AI)          (raw output — no edits)
```

**The whole pipeline is deterministic — no AI anywhere.** The scraper and generator are pure
Python; the generated client is the verbatim output of `FastMCP.from_openapi(spec)` — no tool is
hand-added, edited, pre-processed, or post-processed. A CI test (`test_tools_are_raw_generated_output`)
enforces the last step: every exposed tool must be an `operationId` from the generated spec, or the
build fails.

The only hand-written code is the authenticated transport the generated client *runs on*
(discovery · HMAC session · TLS · envelope unwrap) — things no API spec can express. It is generic,
never edited per-endpoint, and app registration / login live in the CLI, not as injected tools.

- **Exhaustive** — every documented operation across every section (wifi, lan, connection, calls,
  contacts, downloads, fs, nat, dhcp, vpn server + client, pvr, parental control, airmedia,
  system, …) becomes a tool. `login` (auth handshake) and `/ws/` (WebSocket) are excluded. Run
  `freebox-mcp sections` for the live list and counts.
- **Self-maintaining** — regeneration runs on a France-reachable host (GitHub-hosted runners can't
  reach `dev.freebox.fr`); a doc change that alters the spec is tested and released on its own. See
  *Regenerating the spec* below.
- **Secure**: the app token stays on your machine, in the macOS Keychain or in a `0600` file on other
  systems. The box is always reached over HTTPS, verified against the bundled Freebox root CAs, and
  passwords are hidden in tool results. See [SECURITY.md](SECURITY.md).

## Quick start

```bash
# 1. Authorize the app on your Freebox (one time — press the button on the box).
uvx freebox-mcp authorize

# 2. Point your MCP client at it (stdio).
uvx freebox-mcp
```

`authorize` is a **one-time** physical confirmation (Freebox anti-hijack design). After it, the
token is saved and every later session opens automatically — you never touch the box again.

If a tool says **the Freebox did not answer**, this computer is on another network, such as a phone
hotspot, or the box is still starting. You are still paired: there is no need to authorize again, and
the next call looks for the box again.

### MCP client config (Claude Desktop / Claude Code)

```json
{
  "mcpServers": {
    "freebox": { "command": "uvx", "args": ["freebox-mcp"] }
  }
}
```

### Docker

```bash
docker run -i --rm --user "$(id -u):$(id -g)" \
  -e XDG_CONFIG_HOME=/config -v ~/.config/freebox-mcp:/config/freebox-mcp \
  ghcr.io/nelson-proia/freebox-mcp
```

(The container needs LAN access to the box; on Linux add `--network host`. It cannot read the macOS
Keychain, so on a Mac pair with `FREEBOX_CREDENTIAL_STORE=file uvx freebox-mcp authorize`.)

To serve over HTTP instead, only to this computer:

- with `--network host`, add `--http` after the image name;
- without it, add `-p 127.0.0.1:8000:8000` before the image name and `--http --host 0.0.0.0` after
  it. Do not combine this with `--network host`: Docker then ignores `-p`, and the whole network
  reaches the port.

### Run from source, no install

```bash
uvx --from git+https://github.com/Nelson-PROIA/freebox-mcp freebox-mcp discover
```

## What you can do

Because the whole API is exposed, an LLM can chain real tasks:

- List every device on the LAN, then **reboot the box**.
- Set up a **port-forward / NAT redirect** for a self-hosted service.
- **Schedule a TV recording** on the PVR and manage existing recordings.
- **Toggle wifi**, change the SSID/passphrase, split 2.4/5 GHz bands.
- Read live **xDSL / FTTH line stats** (rate, SNR, attenuation).
- Apply **per-device parental controls** and time schedules.
- Configure the built-in **VPN server** and provision **VPN client** tunnels.
- Manage **downloads + RSS feeds**, FTP, network shares, Freeplug & switch ports.

## CLI

```
freebox-mcp                 run the MCP server over stdio (default)
freebox-mcp --http          run over streamable-HTTP (--host/--port)
freebox-mcp authorize       register the app (press the button on the box)
freebox-mcp login           open a session and print granted permissions
freebox-mcp discover        print what the box says about itself, and the address used
freebox-mcp tools           list the generated MCP tools
freebox-mcp sections        list API sections + tool counts (values for FREEBOX_SECTIONS)
freebox-mcp call OP [JSON]  invoke one operation, e.g. `freebox-mcp call get_system`
freebox-mcp migrate-credentials
                            move a pairing saved by an older version to the macOS Keychain
```

`--http` has no password: whoever reaches the port can use every tool. It listens on this computer
only, unless you change `--host`.

## Configuration

| Env var | Default | Purpose |
|---|---|---|
| `FREEBOX_TRANSPORT` | `https` | `https`: verified, at the box's local address. `http` gives up encryption: only for a box too old to answer over HTTPS. |
| `FREEBOX_API_BASE_URL` | — | Another address for the box, e.g. `https://xxxx.fbxos.fr:55688`. To use it from outside, turn on remote access and give the `public_url` that `freebox-mcp discover` prints. |
| `FREEBOX_REQUEST_TIMEOUT` | `20` | How many seconds to wait for an answer. |
| `FREEBOX_SECTIONS` | — | Comma list to expose only some sections, e.g. `wifi,lan,system`. |
| `FREEBOX_EXCLUDE_SECTIONS` | — | Comma list of sections to hide. Setting both this and `FREEBOX_SECTIONS` is an error. |
| `FREEBOX_SHOW_SECRETS` | off | Set to `1` to show passwords, such as the Wi-Fi key, in tool results. A call that sends the text shown in their place back to the box is refused. |
| `FREEBOX_CREDENTIAL_STORE` | `auto` | Where the pairing is kept: `auto` (the Keychain on macOS, a `0600` file elsewhere), `keychain`, or `file`. |
| `FREEBOX_APP_ID` / `FREEBOX_APP_NAME` | `freebox-mcp` / `Freebox MCP` | App identity on the box. |

Scoping the sections keeps the tool surface small when you only care about a few areas.

> **Permissions.** Configuration-changing tools need the `settings` permission. Grant it (and
> `parental`, etc.) for this app in the Freebox OS web UI: *Paramètres ▸ Gestion des accès ▸
> Applications* — no walking to the box.

## Known limitations

- What Free does not document cannot be generated. `get_rrd` has no inputs for that reason: use
  `post_rrd` to read the history, which needs the `settings` permission.
- The path of `post_airmedia_receviers_receiver_name` is misspelled in Free's documentation, so the
  tool is misspelled too.
- When the content of a request has a field named like the identifier in its own path, that
  identifier is called `id__path`: it says which item to change.

## Regenerating the spec

```bash
python -m tools.build            # scrape live docs → parse → emit spec/freebox-openapi.json
python -m tools.build --offline  # rebuild from the committed cache (deterministic; what CI verifies)
```

`dev.freebox.fr` blocks GitHub-hosted runner IPs, so the scrape runs on a **France-reachable host**
— e.g. a daily timer on an always-on Raspberry Pi (`scripts/regenerate.sh`), in a clone of its own.
On a spec change it bumps the version, tags, and pushes; the GitHub **release** pipeline (which needs
no access to the docs host) then publishes PyPI + signed GHCR + GitHub Release automatically. A new
spec that lost a command, a field or a section stops there instead, until somebody has looked
(`tools/compare.py`).

## Development

```bash
uv sync --group dev
uv run pytest                 # unit + integration (mocked); add FREEBOX_TEST=1 for live
uv run ruff check . && uv run ruff format .
```

## License

MIT — see [LICENSE](LICENSE). Not affiliated with Free / Iliad.
