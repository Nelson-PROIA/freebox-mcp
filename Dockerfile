# Build the wheel with uv, then run on a clean slim base as a non-root user.
#
# The wheel is the same for every processor, so it is built once, on the machine that builds. The
# rest comes from uv.lock, so the image holds the versions that were audited and checks their hashes.
# FastMCP looks for a .env in the working directory, which has to be one that anybody can read:
# the README runs the image as the user who owns the pairing file.
# HTTP mode listens on every address here, so it only answers requests made for this computer:
# without that check, a web page could reach it by pointing its own name at this computer.
FROM --platform=$BUILDPLATFORM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder
WORKDIR /src
COPY . .
RUN uv build --wheel --out-dir /dist \
    && uv export --quiet --frozen --no-dev --no-emit-project --output-file /dist/requirements.txt

FROM python:3.12-slim AS runtime
LABEL org.opencontainers.image.source="https://github.com/Nelson-PROIA/freebox-mcp" \
      org.opencontainers.image.description="Spec-driven MCP server for the Freebox OS API" \
      org.opencontainers.image.licenses="MIT"
RUN useradd --create-home --uid 10001 app
COPY --from=builder /dist /tmp/dist
RUN pip install --no-cache-dir --requirement /tmp/dist/requirements.txt \
    && pip install --no-cache-dir --no-deps /tmp/dist/*.whl
USER app
WORKDIR /
ENV FASTMCP_HTTP_HOST_ORIGIN_PROTECTION=true
# stdio MCP by default; pass `--http --host 0.0.0.0` to serve over HTTP.
ENTRYPOINT ["freebox-mcp"]
