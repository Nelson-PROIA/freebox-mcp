"""Pipeline correctness: inventory decode, IR completeness, OpenAPI validity.

These guard the core promise — every documented operation/object/property is
present, every reference resolves, and the emitted spec is valid OpenAPI 3.1.

The nightly job runs them on documentation nobody has read yet, so what is checked against
the real pages is derived from those pages, never a total or a name that Free may change.
"""

from __future__ import annotations

import io
import json
from functools import cache

import pytest
from bs4 import BeautifulSoup

from tools import compare
from tools.build_openapi import request_schema, url_encoded
from tools.common import HTML_DIR
from tools.compare import offered
from tools.inventory import load_inventory
from tools.parse import (
    build_ir,
    listed_parameters,
    load_example,
    object_with_every_field,
    request_body_in_http,
)


@cache
def _page(slug: str) -> BeautifulSoup:
    return BeautifulSoup((HTML_DIR / f"{slug or 'index'}.html").read_text(), "html.parser")


def _paths(operation: dict) -> list[str]:
    alternatives = operation.get("templated_alternatives") or [operation["path"]]
    return ["/" + path.lstrip("/") for path in alternatives]


def test_the_inventory_is_read_whole():
    """Far fewer entries than today would mean that the decoding broke."""
    inv = load_inventory()
    assert inv.version  # e.g. "9ba63963"
    assert {op.method for op in inv.operations} == {"get", "put", "post", "delete"}
    assert len(inv.operations) > 200
    assert len(inv.objects) > 100
    assert len(inv.properties) > 700


def test_ir_is_complete():
    """No documented object or property may be dropped by the parser."""
    inv = load_inventory()
    ir = build_ir(inv)
    inv_props = {(p.object, p.path) for p in inv.properties}
    parsed_props = {(n, p["name"]) for n, s in ir["schemas"].items() for p in s["properties"]}
    missing_objs = [o.name for o in inv.objects if o.name not in ir["schemas"]]
    missing_props = inv_props - parsed_props
    assert missing_objs == [], f"objects dropped: {missing_objs}"
    assert missing_props == set(), f"properties dropped: {sorted(missing_props)[:10]}"
    assert ir["counts"]["operations"] == len(inv.operations)
    assert ir["counts"]["error_codes"] > 200


def test_response_kinds_classified(ir):
    allowed = {"object", "array", "primitive", "none", "unknown"}
    kinds = [o["response_kind"] for o in ir["operations"]]
    assert set(kinds) <= allowed
    # endpoints whose result the docs don't express machine-readably (no linked
    # object, no parseable example) stay honestly untyped — we don't invent a
    # schema for them. This is Free's doc gap, not something we patch.
    assert kinds.count("unknown") < len(kinds) / 10


def test_openapi_is_valid_3_1(spec):
    from openapi_spec_validator import validate

    validate(spec)  # raises on any 3.1 violation
    assert spec["openapi"] == "3.1.0"


def test_every_ref_resolves(spec):
    schemas = set(spec["components"]["schemas"])
    bad = []

    def walk(node, where):
        if isinstance(node, dict):
            ref = node.get("$ref")
            if (
                ref
                and ref.startswith("#/components/schemas/")
                and ref.rsplit("/", 1)[-1] not in schemas
            ):
                bad.append((where, ref))
            for k, v in node.items():
                walk(v, f"{where}/{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{where}[{i}]")

    walk(spec["paths"], "paths")
    walk(spec["components"]["schemas"], "schemas")
    assert bad == [], f"dangling $refs: {bad[:10]}"


def test_paths_and_security(spec, ir):
    in_spec = {(method, path) for path, item in spec["paths"].items() for method in item}
    assert in_spec == {(op["method"], path) for op in ir["operations"] for path in _paths(op)}
    assert "FreeboxSession" in spec["components"]["securitySchemes"]
    # security is declared once, globally — no per-op/per-section tweaks in the spec
    assert spec.get("security") == [{"FreeboxSession": []}]
    assert not any("security" in op for item in spec["paths"].values() for op in item.values())


@pytest.mark.parametrize(
    ("written", "meant"),
    [
        ('{"src": "a", /* /Disque dur/a */ "dst": "b"}', {"src": "a", "dst": "b"}),
        ('{"files": ["a", /* one */ ], // rest is found\n}', {"files": ["a"]}),
        ('{"dst": "a"\n   "password": ""\n}', {"dst": "a", "password": ""}),
        ('{"mapping": [ ... ], "resolution": 48}', {"mapping": [], "resolution": 48}),
        ('{"mapping": ["on", "off", ... ]}', {"mapping": ["on", "off"]}),
        ('{enabled: true, "note": "a, b: c"}', {"enabled": True, "note": "a, b: c"}),
        ('{"note": "keep // this /* and */ this,]"}', {"note": "keep // this /* and */ this,]"}),
        ('{"note": "[ ... ] and ...", // odd\n}', {"note": "[ ... ] and ..."}),
        ("{not json at all", None),
    ],
)
def test_hand_written_examples_are_read_without_touching_strings(written, meant):
    assert load_example(written) == meant


def test_a_request_body_is_read_from_the_http_example():
    request = "POST /api/v4/rrd/ HTTP/1.1\nHost: mafreebox.freebox.fr\n\n"
    assert request_body_in_http(request + '{"db": "temp"}') == ({"db": "temp"}, False)
    assert request_body_in_http(request + "url=a%20b\n&dir=c") == ({"url": "a b", "dir": "c"}, True)
    assert request_body_in_http(request) == (None, False)
    assert request_body_in_http('HTTP/1.1 200 OK\n\n{"success": true}') == (None, False)


@pytest.mark.parametrize(
    ("sent", "returned", "linked", "found"),
    [
        ({"db": "value", "fields": "array"}, {}, None, "Fetch"),
        ({"db": "value"}, {}, "Entry", "Entry"),
        ({"db": "value", "fields": "array"}, {}, "Entry", "Fetch"),
        ({"db": "value"}, {}, None, None),
        ({"db": "value"}, {"db": "value", "time": "value"}, None, "Entry"),
        ({"fields": "value"}, {}, None, None),
        ({"unknown": "value"}, {}, "Entry", None),
        ({}, {}, None, None),
        ({}, {}, "Entry", "Entry"),
    ],
)
def test_a_request_follows_the_object_that_has_what_it_sends(sent, returned, linked, found):
    page = {
        "Fetch": {"db": "value", "fields": "array", "precision": "value"},
        "Entry": {"db": "value", "time": "value"},
    }
    assert object_with_every_field(sent, returned, linked, page) == found


def test_a_list_of_parameters_is_read_without_those_in_the_path():
    page = BeautifulSoup(
        """<dd><table class="field-list"><tr><td><ul>
        <li><strong>id</strong> (<em>int</em>) \u2013 The disk</li>
        <li><strong>files</strong> (<em>string[]</em>) \u2013 The files \u2013 all of them</li>
        <li><strong>force</strong> (<em>bool</em>) \u2013 Whatever happens</li>
        </ul></td></tr></table></dd>""",
        "html.parser",
    )
    files, force = listed_parameters(page.dd, "/disk/{id}/copy", set())

    assert (files.name, files.type["kind"], files.type["items"]["json_type"]) == (
        "files",
        "array",
        "string",
    )
    assert files.description == "The files \u2013 all of them"
    assert (force.name, force.type["json_type"]) == ("force", "boolean")


def test_a_field_the_documentation_sends_is_never_read_only():
    text = {"kind": "primitive", "json_type": "string"}
    link = {
        "properties": [
            {"name": "path", "type": text, "readonly": True, "description": "What to share"},
            {"name": "token", "type": text, "readonly": True},
        ]
    }
    operation = {
        "request_object": "ShareLink",
        "example_request_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "expire": {"type": "integer"}},
        },
    }
    assert request_schema(operation, {"schemas": {"ShareLink": link}}) == {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "What to share"},
            "token": {"type": "string", "readOnly": True},
            "expire": {"type": "integer"},
        },
    }


def test_yes_and_no_are_written_the_way_the_box_reads_them_in_an_address(spec):
    asked = {"type": "boolean", "description": "Only folders"}
    assert url_encoded(asked) == {
        "type": "integer",
        "enum": [0, 1],
        "description": "Only folders (1 for yes, 0 for no)",
    }
    assert url_encoded({"type": "string"}) == {"type": "string"}
    in_addresses = [
        parameter["schema"].get("type")
        for item in spec["paths"].values()
        for operation in item.values()
        for parameter in operation.get("parameters", [])
    ]
    assert "boolean" not in in_addresses


def test_every_write_with_a_documented_body_accepts_one(spec, ir):
    """Looks for something after the headers of the raw example, whatever the parser made of it."""
    unread = []
    for operation in ir["operations"]:
        if operation["method"] not in ("post", "put"):
            continue
        entry = _page(operation["page"]).find("dt", id=operation["anchor"])
        examples = [pre.get_text().strip() for pre in entry.find_next_sibling("dd").find_all("pre")]
        sends = any(text.startswith(("POST ", "PUT ")) and "\n\n" in text for text in examples)
        for path in _paths(operation):
            if sends and "requestBody" not in spec["paths"][path][operation["method"]]:
                unread.append(operation["operation_id"])
    assert unread == []


def test_every_tool_accepts_what_the_documentation_shows_being_sent(spec, ir):
    """A field that is only listed may be described as read-only. One that is sent may not."""
    accepted = offered(spec)
    refused = []
    for operation in ir["operations"]:
        if operation.get("templated_alternatives"):
            continue
        followed = ir["schemas"].get(operation["request_object"], {}).get("properties", [])
        read_only = {field["name"] for field in followed if field["readonly"]}
        sent = (operation.get("example_request_schema") or {}).get("properties", {})
        listed = {parameter["name"] for parameter in operation["listed_parameters"]}
        inputs = {f"{operation['operation_id']}: {name}" for name in {*sent, *(listed - read_only)}}
        refused.extend(inputs - accepted)
    assert refused == []


def _taking(tool: str, schema: dict) -> dict:
    content = {"application/json": {"schema": schema}}
    return {"operationId": tool, "requestBody": {"content": content}}


def test_a_lost_command_or_field_is_named_and_an_addition_is_welcome(monkeypatch, capsys):
    def exit_code(before: dict, after: dict) -> int:
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(before)))
        monkeypatch.setattr(compare, "read_json", lambda path: after)
        return compare.main()

    shared = {"$ref": "#/components/schemas/Fetch"}
    larger = {
        "components": {"schemas": {"Fetch": {"properties": {"db": {}, "from": {}}}}},
        "paths": {
            "/system/": {"get": {"operationId": "get_system"}},
            "/rrd/": {"post": _taking("post_rrd", shared)},
            "/lan/": {
                "put": _taking("put_lan", {"properties": {"name": {}, "ip": {}}})
                | {"tags": ["lan"]}
            },
        },
    }
    smaller = json.loads(json.dumps(larger))
    del smaller["paths"]["/system/"]
    del smaller["components"]["schemas"]["Fetch"]["properties"]["db"]
    smaller["paths"]["/lan/"]["put"] = _taking("put_lan", {"properties": {"name": {}}})

    assert exit_code(before=smaller, after=larger) == 0
    assert exit_code(before=larger, after=smaller) == 1
    named = [line.strip() for line in capsys.readouterr().err.splitlines()]
    assert named[1:] == ["get_system", "post_rrd: db", "put_lan: ip", "section lan"]
