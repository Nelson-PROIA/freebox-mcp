#!/usr/bin/env bash
# Regenerate the Freebox OpenAPI spec from the live docs and, if it changed,
# test + bump + tag + push — which triggers the GitHub release pipeline
# (PyPI + GHCR + GitHub Release).
#
# Run this on a France-reachable, always-on machine (e.g. a systemd timer on your
# Raspberry Pi), in a clone of its own: dev.freebox.fr blocks GitHub-hosted runner IPs, so
# the *scrape* can't run on GitHub. The release pipeline it triggers DOES run on GitHub.
#
# Every run starts again from main on GitHub, because what an earlier one left behind (files, or
# a release that could not be pushed) would block all the later ones. Work that this job did not
# make is never thrown away: the run stops instead.
# A spec that lost a command or a field is not released: tools/compare.py lists what is missing
# and the run fails until somebody has looked. The tag is what publishes, so it is pushed by
# name, together with the commit or not at all (--follow-tags skips a plain tag).
#
# Optional alerting (set in the systemd unit / env, not committed):
#   FREEBOX_REGEN_ALERT_URL      POST'd a message if a run FAILS (e.g. an ntfy.sh topic)
#   FREEBOX_REGEN_HEARTBEAT_URL  GET on every successful run (e.g. a healthchecks.io ping)
set -euo pipefail
# cron/systemd run with a minimal PATH; uv installs to ~/.local/bin by default.
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
cd "$(dirname "$0")/.."

_alert() { [ -n "${FREEBOX_REGEN_ALERT_URL:-}" ] && curl -fsS -m 15 -d "$1" "$FREEBOX_REGEN_ALERT_URL" >/dev/null 2>&1 || true; }
_beat() { [ -n "${FREEBOX_REGEN_HEARTBEAT_URL:-}" ] && curl -fsS -m 15 "$FREEBOX_REGEN_HEARTBEAT_URL" >/dev/null 2>&1 || true; }
# Alert on any unexpected failure (scrape break, test failure, push error, …).
trap 'rc=$?; [ $rc -ne 0 ] && _alert "freebox-mcp regen FAILED (exit $rc) on $(hostname) — check journalctl -u freebox-regen"' EXIT

WRITTEN=(tools/cache spec uv.lock pyproject.toml src/freebox_mcp/__init__.py)
MESSAGE="chore: regenerate Freebox API spec"

git fetch --quiet origin main
if ! git diff --quiet HEAD -- . "${WRITTEN[@]/#/:!}" ||
  [ -n "$(git log --format=%s FETCH_HEAD..main | grep -v "^$MESSAGE")" ]; then
  echo "This checkout holds work that GitHub does not have. Run this job in its own clone." >&2
  exit 1
fi
git checkout --quiet --force -B main FETCH_HEAD
uv sync --group dev
uv run python -m tools.build # online scrape + deterministic rebuild

if git diff --quiet -- spec/freebox-openapi.json; then
  echo "$(date -u +%FT%TZ) no API change."
  git checkout -- tools/cache spec uv.lock
  _beat
  exit 0
fi

echo "$(date -u +%FT%TZ) spec changed — testing and releasing."
git show HEAD:spec/freebox-openapi.json | uv run python -m tools.compare
uv run pytest -q
NEW="$(uv run python -m tools.bump)"
uv lock
git add -- "${WRITTEN[@]}"
git commit -m "$MESSAGE → v${NEW}"
git tag --force "v${NEW}"
git push --atomic origin HEAD "v${NEW}"
echo "$(date -u +%FT%TZ) released v${NEW} (GitHub release pipeline will publish)."
_alert "freebox-mcp: released v${NEW} (Freebox API changed)"
_beat
