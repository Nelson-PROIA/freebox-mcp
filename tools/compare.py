"""Stop the nightly release when something the tools offered has disappeared.

    git show HEAD:spec/freebox-openapi.json | python -m tools.compare

A page that Free moved, or a sentence they reworded, can make the parser lose commands, fields or
sections while every test still passes. Additions are what the job is there to release. A loss is
listed and ends the job with an error, so that somebody looks at it: when Free really removed
something, committing the new spec by hand accepts it.
"""

from __future__ import annotations

import json
import sys

from .common import OPENAPI_PATH, read_json


def offered(spec: dict) -> set[str]:
    """Every tool of a spec, every input that each of them accepts, and every section.

    The sections matter because people name them in ``FREEBOX_SECTIONS``.
    """
    schemas = spec["components"]["schemas"]
    found = set()
    for operations in spec["paths"].values():
        for operation in operations.values():
            tool = operation["operationId"]
            inputs = {parameter["name"] for parameter in operation.get("parameters", [])}
            for content in operation.get("requestBody", {}).get("content", {}).values():
                schema = content["schema"]
                if "$ref" in schema:
                    schema = schemas[schema["$ref"].rsplit("/", 1)[-1]]
                fields = schema.get("properties", {}).items()
                inputs |= {name for name, field in fields if not field.get("readOnly")}
            found |= {tool} | {f"{tool}: {name}" for name in inputs}
            found |= {f"section {tag}" for tag in operation.get("tags", [])}
    return found


def main() -> int:
    lost = sorted(offered(json.load(sys.stdin)) - offered(read_json(OPENAPI_PATH)))
    if lost:
        print("The new spec no longer offers:", *lost, sep="\n  ", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
