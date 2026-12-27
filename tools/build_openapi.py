"""Turn the intermediate representation into an OpenAPI 3.1 document.

Pure, deterministic, GENERIC transform: ``tools/cache/ir.json`` ->
``spec/freebox-openapi.json``. No network, no AI, no curated data, no per-endpoint
or per-section special-casing. It maps only what the doc structure deterministically
provides; whatever the docs don't express stays generic/untyped (and self-corrects
when the docs change). This is the step CI runs on every regeneration.

Design notes
------------
* Freebox wraps every JSON reply in an ``APIResponse`` envelope
  ``{success, result, error_code, msg}``. The server unwraps ``result`` on
  success and raises on failure, so each operation's 200 schema describes the
  *unwrapped* result, while ``APIResponse`` stays documented in components.
* Paths are version-stripped (``/wifi/config/`` not ``/api/v2/wifi/config/``).
  The running server prepends ``/api/v{major}`` from live discovery, so the
  static spec is independent of the box's firmware version.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from .common import (
    IR_PATH,
    MANIFEST_PATH,
    OPENAPI_PATH,
    SPEC_META_PATH,
    read_json,
    write_json,
)
from .parse import operation_id

WORDS = ("summary", "introduction", "description")


def _ref(name: str) -> dict:
    return {"$ref": f"#/components/schemas/{name}"}


def schema_from_typespec(t: dict, known: set[str]) -> dict:
    kind = t.get("kind")
    if kind == "ref":
        ref = t.get("ref")
        return _ref(ref) if ref in known else {"type": "object", "additionalProperties": True}
    if kind == "array":
        sch: dict[str, Any] = {
            "type": "array",
            "items": schema_from_typespec(t.get("items") or {}, known),
        }
        if t.get("min_items") is not None:
            sch["minItems"] = t["min_items"]
        if t.get("max_items") is not None:
            sch["maxItems"] = t["max_items"]
        return sch
    if kind == "object":
        return {"type": "object", "additionalProperties": True}
    # primitive
    out: dict[str, Any] = {"type": t.get("json_type", "string")}
    fmt = t.get("format")
    if fmt == "unix-timestamp":
        out["description"] = "Unix timestamp (seconds since epoch)."
    elif fmt in ("ipv4", "ipv6"):
        out["format"] = fmt
    elif fmt == "mac":
        out["format"] = "mac"
    return out


def property_schema(prop: dict, known: set[str]) -> dict:
    sch = schema_from_typespec(prop["type"], known)
    desc_parts = []
    if prop.get("description"):
        desc_parts.append(prop["description"])
    if prop.get("enum"):
        values = [e["value"] for e in prop["enum"]]
        is_container = sch.get("type") in ("array", "object")
        if sch.get("type") == "integer" and all(v.lstrip("-").isdigit() for v in values):
            sch["enum"] = [int(v) for v in values]
        elif not is_container:
            sch["enum"] = values
        meanings = {e["value"] or '""': e.get("description") for e in prop["enum"]}
        explained = [
            f"`{value}`: {meaning}" if meaning else f"`{value}`"
            for value, meaning in meanings.items()
            if meaning or is_container
        ]
        if explained:
            desc_parts.append("Values: " + "; ".join(explained))
    if desc_parts:
        existing = sch.pop("description", None)
        if existing:
            desc_parts.append(existing)
        sch["description"] = " — ".join(desc_parts)
    if prop.get("readonly"):
        sch["readOnly"] = True
    if prop.get("writeonly"):
        sch["writeOnly"] = True
    return sch


def build_components(ir: dict) -> dict:
    known = set(ir["schemas"])
    schemas: dict[str, Any] = {}
    for name, s in ir["schemas"].items():
        props = {p["name"]: property_schema(p, known) for p in s["properties"]}
        obj: dict[str, Any] = {"type": "object", "properties": props}
        if s.get("description"):
            obj["description"] = s["description"]
        schemas[name] = obj

    schemas.setdefault(
        "APIResponse",
        {
            "type": "object",
            "description": "Standard Freebox response envelope. The server unwraps `result`.",
            "properties": {
                "success": {"type": "boolean"},
                "result": {"description": "Endpoint-specific payload."},
                "error_code": {"type": "string"},
                "msg": {"type": "string"},
                "uid": {"type": "string"},
            },
            "required": ["success"],
        },
    )
    return schemas


def result_schema(op: dict, known: set[str]) -> dict | None:
    """The *unwrapped* result schema for an operation's 200 response."""
    kind = op.get("response_kind")
    ref = op.get("response_object")
    inferred = op.get("response_inferred_schema")
    if kind == "object" and ref:
        return _ref(ref) if ref in known else {"type": "object"}
    if kind == "array":
        if ref:
            return {"type": "array", "items": _ref(ref) if ref in known else {"type": "object"}}
        return inferred or {"type": "array", "items": {}}
    if kind in ("object", "primitive") and inferred:
        return inferred
    if kind == "none":
        return None
    # not expressed by the docs -> permissive
    return {"description": "Result payload not expressed in the documentation."}


def url_encoded(value: dict) -> dict:
    """An input as it must be written in an address or a form, which carry text and no types.

    There the box reads 1 as yes, and ignores ``true`` without a word (seen on firmware 4.13.7).
    """
    if value.get("type") != "boolean":
        return value
    meaning = "1 for yes, 0 for no"
    described = f"{value['description']} ({meaning})" if value.get("description") else meaning
    return {**value, "type": "integer", "enum": [0, 1], "description": described}


def request_schema(op: dict, ir: dict) -> dict | None:
    """What a write accepts: the documented object, and every field the docs show being sent.

    An object describes the answer as well as the request, so some fields are marked read-only
    although the operation's own example sends them. Those are writable here. A field keeps the
    value that the example gives it, which is often all that tells how to write one.
    """
    known = set(ir["schemas"])
    example = op.get("example_request_schema") or {}
    if example.get("type", "object") != "object":
        return example
    described = ir["schemas"].get(op.get("request_object"), {}).get("properties", [])
    documented = {p["name"]: property_schema(p, known) for p in described}
    listed = {p["name"]: property_schema(p, known) for p in op.get("listed_parameters", [])}
    if op.get("example_request_form"):
        listed = {name: url_encoded(value) for name, value in listed.items()}
    sent = example.get("properties", {})
    inputs: dict[str, dict] = {**sent, **listed}
    for name in sent.keys() & listed.keys():
        if sent[name].get("type") == listed[name].get("type"):
            inputs[name] = {**sent[name], **listed[name]}
    if op.get("request_object") in known:
        added = {
            name: {k: v for k, v in documented.get(name, shown).items() if k != "readOnly"}
            for name, shown in inputs.items()
            if name not in documented or (name in sent and "readOnly" in documented[name])
        }
        fields = {**documented, **added}
        for name, shown in sent.items():
            if "examples" in shown and shown["type"] == fields[name].get("type", "object"):
                fields[name] = {**fields[name], "examples": shown["examples"]}
        if fields == documented:
            return _ref(op["request_object"])
        return {"type": "object", "properties": fields}
    if not example and not listed:
        return None
    return {"type": "object", "properties": inputs, "additionalProperties": True}


def operation_object(op: dict, ir: dict) -> dict:
    known = set(ir["schemas"])
    page = op["page"]
    section = ir.get("sections", {}).get(page, {})

    parameters = []
    seen_params = set()
    for name in op.get("path_params", []):
        seen_params.add(name)
        # The docs don't state path-param types; a URL segment is a string. We don't
        # guess (e.g. "id" -> integer) — that would be inventing data Free didn't give.
        value: dict[str, Any] = {"type": "string"}
        if name in op.get("path_examples", {}):
            value["examples"] = [op["path_examples"][name]]
        parameters.append({"name": name, "in": "path", "required": True, "schema": value})
    for name in op.get("query_params", []):
        if name in seen_params:
            continue
        seen_params.add(name)
        parameters.append(
            {"name": name, "in": "query", "required": False, "schema": {"type": "string"}}
        )

    request_body: dict[str, Any] | None = None
    takes_body = op["method"] in ("post", "put")
    schema = request_schema(op, ir) if takes_body else None
    if schema is not None:
        content: dict[str, Any] = {"schema": schema}
        if op.get("request_object") not in known and op.get("example_request") is not None:
            content["example"] = op["example_request"]
        media_type = (
            "application/x-www-form-urlencoded"
            if op.get("example_request_form")
            else "application/json"
        )
        request_body = {"content": {media_type: content}}
        if op.get("request_object") in known:
            request_body["required"] = True
    for parameter in [] if takes_body else op.get("listed_parameters", []):
        value = url_encoded(property_schema(parameter, known))
        description = value.pop("description", None)
        parameters.append(
            {
                "name": parameter["name"],
                "in": "query",
                "required": False,
                **({"description": description} if description else {}),
                "schema": value,
            }
        )

    res = result_schema(op, known)
    ok_content = {"application/json": {"schema": res}} if res is not None else None
    responses: dict[str, Any] = {
        "200": {
            "description": "Success. Body is the unwrapped `result` of the Freebox APIResponse.",
            **({"content": ok_content} if ok_content else {}),
        },
        "default": {
            "description": "Freebox error (APIResponse with success=false).",
            "content": {"application/json": {"schema": _ref("APIResponse")}},
        },
    }

    summary = op.get("summary") or op["operation_id"]
    err_codes = section.get("error_codes", [])
    desc_parts = [text for text in (op.get("introduction"), op.get("description")) if text]
    if not (desc_parts and desc_parts[0].lower().startswith(summary.lower())):
        desc_parts.insert(0, summary)
    if err_codes:
        desc_parts.append("Error codes: " + ", ".join(f"`{e['code']}`" for e in err_codes[:30]))

    obj: dict[str, Any] = {
        "operationId": op["operation_id"],
        "summary": summary[:120],
        "description": "\n\n".join(desc_parts),
        "tags": [page],
        "responses": responses,
        # No per-op/per-section security tweak — every op inherits the spec-level
        # `security` uniformly. (The auth handshake is handled by the transport.)
        "x-freebox": {
            "page": page,
            "doc_anchor": op.get("anchor"),
            "doc_version_prefix": op.get("doc_version_prefix"),
            "envelope": True,
            "error_codes": err_codes,
        },
    }
    if parameters:
        obj["parameters"] = parameters
    if request_body:
        obj["requestBody"] = request_body
    return obj


def object_for(word: str, documented: str | None, schemas: dict) -> str | None:
    """The object one alternative works with, e.g. ContactEmail for ``emails``.

    Free documents such operations once, with the object of the first alternative.
    """
    family = re.sub(r"[A-Z][a-z]*$", "", documented or "")
    for other in schemas if family else ():
        kind = other.removeprefix(family)
        if kind not in ("", other) and word.lower().startswith(kind.lower()):
            return other
    return documented


def alternatives(op: dict, ir: dict) -> list[dict]:
    """One operation for each path that Free documents as one, e.g. ``[number,address]/{id}``."""
    paths = op.get("templated_alternatives")
    if not paths:
        return [op]
    schemas = ir["schemas"]
    first = next(iter(paths.values()))
    named = [name for name in op["referenced_objects"] if object_for(first, name, schemas) == name]
    found = []
    for path, word in paths.items():
        one = {**op, "path": path, "operation_id": operation_id(op["method"], path)}
        for role in ("request_object", "response_object"):
            one[role] = object_for(word, op.get(role), schemas)
        for text in WORDS:
            for name in named:
                one[text] = one[text].replace(name, str(object_for(word, name, schemas)))
            one[text] = re.sub(rf"\b{re.escape(first)}\b", word, one[text])
        if one["request_object"] != op.get("request_object"):
            one["example_request"] = one["example_request_schema"] = None
        found.append(one)
    return found


def expand_paths(ir: dict) -> dict:
    paths: dict[str, Any] = {}
    for documented in ir["operations"]:
        for op in alternatives(documented, ir):
            path = "/" + op["path"].lstrip("/")
            paths.setdefault(path, {})[op["method"]] = operation_object(op, ir)
    return paths


def build_openapi(ir: dict, version: str) -> dict:
    tags = [
        {"name": s["slug"], "description": s.get("title", s["slug"])}
        for s in sorted(ir.get("sections", {}).values(), key=lambda s: s["slug"])
        if s["slug"] != "index"
    ]
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Freebox OS API",
            "version": version,
            "summary": "Local API of the Freebox Server gateway.",
            "description": (
                "Generated from the official Freebox OS documentation "
                "(https://dev.freebox.fr/sdk/os/). Paths are version-stripped; the "
                "server prepends `/api/v{major}` from live discovery. Every reply is "
                "wrapped in an APIResponse envelope which the server unwraps to `result`."
            ),
            "license": {"name": "MIT", "identifier": "MIT"},
            "x-freebox-doc-version": ir["doc_version"],
            "x-freebox-doc-source": "https://dev.freebox.fr/sdk/os/",
        },
        "servers": [
            {
                "url": "https://{api_domain}:{https_port}/api/{api_major}",
                "description": "Discovered at runtime from https://mafreebox.freebox.fr/api_version",
                "variables": {
                    "api_domain": {"default": "mafreebox.freebox.fr"},
                    "https_port": {"default": "443"},
                    "api_major": {"default": "v8"},
                },
            }
        ],
        "security": [{"FreeboxSession": []}],
        "tags": tags,
        "paths": expand_paths(ir),
        "components": {
            "securitySchemes": {
                "FreeboxSession": {
                    "type": "apiKey",
                    "in": "header",
                    "name": "X-Fbx-App-Auth",
                    "description": "Session token from POST /login/session/ (challenge + HMAC-SHA1).",
                }
            },
            "schemas": build_components(ir),
        },
    }


def main() -> int:
    ir = read_json(IR_PATH)
    version = os.environ.get("FREEBOX_MCP_SPEC_VERSION") or ir["doc_version"]

    spec = build_openapi(ir, version)
    write_json(OPENAPI_PATH, spec)

    manifest = read_json(MANIFEST_PATH) if Path(MANIFEST_PATH).exists() else {}
    n_ops = sum(
        len([m for m in v if m in ("get", "post", "put", "delete")]) for v in spec["paths"].values()
    )
    meta = {
        "doc_version": ir["doc_version"],
        "doc_source": "https://dev.freebox.fr/sdk/os/",
        "scraped_at": manifest.get("scraped_at"),
        "spec_version": version,
        "counts": {
            "paths": len(spec["paths"]),
            "operations": n_ops,
            "schemas": len(spec["components"]["schemas"]),
            "error_codes": ir["counts"].get("error_codes", 0),
        },
    }
    write_json(SPEC_META_PATH, meta)
    print(f"OpenAPI {spec['openapi']}  version={version}  doc={ir['doc_version']}")
    print(
        f"paths={len(spec['paths'])} operations={n_ops} schemas={len(spec['components']['schemas'])}"
    )
    print(f"-> {OPENAPI_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
