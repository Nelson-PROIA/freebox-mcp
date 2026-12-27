"""Pipeline correctness: inventory decode, IR completeness, OpenAPI validity.

These guard the core promise — every documented operation/object/property is
present, every reference resolves, and the emitted spec is valid OpenAPI 3.1.
"""

from __future__ import annotations

import pytest

from tools.inventory import load_inventory
from tools.parse import build_ir, load_example, object_matching, request_body_in_http


def _operation(spec: dict, operation_id: str) -> dict:
    return next(
        op
        for item in spec["paths"].values()
        for op in item.values()
        if isinstance(op, dict) and op.get("operationId") == operation_id
    )


def _body_schema(spec: dict, operation_id: str) -> dict:
    ((_, content),) = _operation(spec, operation_id)["requestBody"]["content"].items()
    return content["schema"]


def test_inventory_counts():
    inv = load_inventory()
    assert inv.version  # e.g. "9ba63963"
    methods = {}
    for op in inv.operations:
        methods[op.method] = methods.get(op.method, 0) + 1
    assert len(inv.operations) == 220
    assert methods == {"get": 107, "put": 49, "post": 40, "delete": 24}
    assert len(inv.objects) == 117
    assert len(inv.properties) == 814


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
    assert ir["counts"]["operations"] == 220
    assert ir["counts"]["error_codes"] > 250


def test_response_kinds_classified():
    ir = build_ir(load_inventory())
    allowed = {"object", "array", "primitive", "none", "unknown"}
    kinds = {o["response_kind"] for o in ir["operations"]}
    assert kinds <= allowed
    # endpoints whose result the docs don't express machine-readably (no linked
    # object, no parseable example) stay honestly untyped — we don't invent a
    # schema for them. This is Free's doc gap, not something we patch.
    unknown = [o for o in ir["operations"] if o["response_kind"] == "unknown"]
    assert len(unknown) <= 20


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


def test_paths_and_security(spec):
    assert all(p.startswith("/") for p in spec["paths"])
    assert "FreeboxSession" in spec["components"]["securitySchemes"]
    # security is declared once, globally — no per-op/per-section tweaks in the spec
    assert spec.get("security") == [{"FreeboxSession": []}]
    assert all(
        "security" not in op
        for item in spec["paths"].values()
        for m, op in item.items()
        if m in ("get", "post", "put", "delete")
    )
    n_ops = sum(
        1 for item in spec["paths"].values() for m in item if m in ("get", "post", "put", "delete")
    )
    assert n_ops == 232


@pytest.mark.parametrize(
    ("written", "meant"),
    [
        ('{"src": "a", /* /Disque dur/a */ "dst": "b"}', {"src": "a", "dst": "b"}),
        ('{"files": ["a", /* one */ ], // rest is found\n}', {"files": ["a"]}),
        ('{"dst": "a"\n   "password": ""\n}', {"dst": "a", "password": ""}),
        ('{"note": "keep // this /* and */ this,]"}', {"note": "keep // this /* and */ this,]"}),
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


def test_an_object_is_matched_only_when_exactly_one_has_every_field():
    page = {"Fetch": {"db", "fields", "precision"}, "Entry": {"db", "time"}}
    assert object_matching({"db": "temp", "fields": []}, page) == "Fetch"
    assert object_matching({"db": "temp"}, page) is None
    assert object_matching({"unknown": 1}, page) is None
    assert object_matching({}, page) is None


def test_every_write_with_a_documented_body_accepts_one(spec):
    without = {
        op["operationId"]
        for item in spec["paths"].values()
        for method, op in item.items()
        if method in ("post", "put") and "requestBody" not in op
    }
    assert without == {
        "post_downloads_feeds_feed_id_items_item_id_download",
        "post_downloads_feeds_feed_id_items_mark_all_as_read",
        "post_downloads_feeds_fetch",
        "post_downloads_feeds_id_fetch",
        "post_login_logout",
        "post_system_reboot",
        "post_wifi_ap_id_neighbors_scan",
    }


def test_history_and_file_tools_take_their_documented_fields(spec):
    assert _body_schema(spec, "post_rrd")["$ref"] == "#/components/schemas/RRDFetch"
    assert {"db", "date_start", "date_end"} <= set(
        spec["components"]["schemas"]["RRDFetch"]["properties"]
    )
    assert set(_body_schema(spec, "post_fs_cp")["properties"]) == {"files", "dst", "mode"}
    download = _operation(spec, "post_downloads_add")["requestBody"]["content"]
    assert list(download) == ["application/x-www-form-urlencoded"]
