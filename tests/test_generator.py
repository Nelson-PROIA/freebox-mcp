"""What the generator makes of the odd things found in Free's documentation, on a small page."""

from __future__ import annotations

import pytest

from tools import parse
from tools.build_openapi import build_openapi
from tools.inventory import Inventory, JsonObject, Operation
from tools.parse import build_ir


def _property(name: str, kind: str, text: str = "") -> str:
    title = f'<dt><code class="descname">{name}</code> {kind}</dt>'
    return f'<dl class="json property">{title}<dd>{text}</dd></dl>'


def _values(*rows: tuple[str, str]) -> str:
    cells = "".join(f"<tr><td>{value}</td><td>{meaning}</td></tr>" for value, meaning in rows)
    return f"<table><tbody>{cells}</tbody></table>"


OBJECTS = {
    "CardNumber": _property("contact_id", "int") + _property("number", "string"),
    "CardEmail": _property("contact_id", "int") + _property("email", "string"),
    "Radio": _property("id", "int") + _property("config", "RadioConfig"),
    "Network": _property("id", "int")
    + _property("name", "string")
    + _property("config", "NetworkConfig"),
    "NetworkConfig": _property(
        "shared",
        "bool",
        "use the shared settings" + _property("cipher", "enum", _values(("wpa", "older"))),
    )
    + _property("source", "enum", "where from" + _values(("‘’ (empty string)", "automatic")))
    + _property("days", "array of string", _values(("holidays", ""), ("weekend", "two days"))),
}


def _operation(path: str, heading: str, prose: str, request: str, answer: str = ""):
    """An operation as the inventory lists it, and its piece of the page."""
    html = f"""<h3>{heading}<a class="headerlink">¶</a></h3>
        <dl><dt id="{path}"></dt><dd>{prose}
        <p>Example request:</p><div class="highlight-http"><pre>{request}</pre></div>
        <p>Example response:</p><div class="highlight-javascript"><pre>{answer}</pre></div>
        </dd></dl>"""
    return Operation(request.split()[0].lower(), path, "test", path), html


def _link(name: str, verb: str = "Update") -> str:
    return f'<p>{verb} the <a class="reference" href="#{name}">{name}</a></p>'


OPERATIONS = [
    _operation(
        "/api/v4/[number,email]/",
        "Create a contact number",
        _link("CardNumber", "Creates"),
        'POST /api/v4/number/ HTTP/1.1\nHost: box\n\n{"contact_id": 1, "number": "01"}',
    ),
    _operation(
        "/api/v4/contact/{id}/[numbers|emails]/",
        "Get the list of numbers",
        _link("CardNumber", "Returns"),
        "GET /api/v4/contact/1/numbers/ HTTP/1.1",
    ),
    _operation(
        "/api/v4/radio/{id}",
        "Update a radio",
        _link("Radio"),
        'PUT /api/v4/radio/0 HTTP/1.1\n\n{"config": {}}',
        '{"success": true, "result": {"id": 0, "config": {}}}',
    ),
    _operation(
        "/api/v4/network/{id}",
        "Update a network",
        _link("Radio"),
        'PUT /api/v4/network/a%3Ab HTTP/1.1\n\n{"config": {}}',
        '{"success": true, "result": {"id": 0, "name": "home", "config": {}}}',
    ),
    _operation(
        "/api/v4/network/reset",
        "Reset every network",
        _link("Network"),
        "POST /api/v4/network/reset HTTP/1.1\nHost: box",
    ),
    _operation(
        "/api/v4/files/{path}",
        "List files",
        """<table class="field-list"><tr><td><ul>
        <li><strong>hidden</strong> (<em>bool</em>) – Show hidden files</li>
        </ul></td></tr></table>""",
        "GET /api/v4/files/L0E= HTTP/1.1",
    ),
    _operation(
        "/api/v4/files/{path}/copy",
        "Copy a file",
        "<p>Paths are encoded.</p><p>** Example request**:</p>",
        'POST /api/v4/files/L0E=/copy HTTP/1.1\n\n{"to": "L0I=", "comment": ""}',
    ),
]


@pytest.fixture
def spec(tmp_path, monkeypatch) -> dict:
    """The spec of a small page that has one of each."""
    page = "<h1>Test</h1>"
    for name, properties in OBJECTS.items():
        page += f'<dl class="object"><dt id="{name}"></dt><dd>{properties}</dd></dl>'
    (tmp_path / "test.html").write_text(page + "".join(html for _, html in OPERATIONS))
    monkeypatch.setattr(parse, "HTML_DIR", tmp_path)
    inventory = Inventory(
        project="test",
        version="1",
        operations=[operation for operation, _ in OPERATIONS],
        objects=[JsonObject(name, "test", name) for name in OBJECTS],
        properties=[],
    )
    return build_openapi(build_ir(inventory), "1")


def _body(operation: dict) -> dict:
    return operation["requestBody"]["content"]["application/json"]["schema"]


def test_paths_documented_as_one_become_one_tool_each(spec):
    names = {
        operation["operationId"]: path
        for path, item in spec["paths"].items()
        for operation in item.values()
    }
    assert names["post_number"] == "/number/"
    assert names["post_email"] == "/email/"
    assert names["get_contact_id_numbers"] == "/contact/{id}/numbers/"
    assert names["get_contact_id_emails"] == "/contact/{id}/emails/"


def test_each_of_those_tools_has_its_own_object_and_words(spec):
    number, email = spec["paths"]["/number/"]["post"], spec["paths"]["/email/"]["post"]
    assert _body(number) == {"$ref": "#/components/schemas/CardNumber"}
    assert _body(email) == {"$ref": "#/components/schemas/CardEmail"}
    assert email["description"] == "Create a contact email\n\nCreates the CardEmail"


def test_the_heading_describes_a_tool_and_a_copied_sentence_does_not(spec):
    assert spec["paths"]["/files/{path}/copy"]["post"]["description"] == (
        "Copy a file\n\nPaths are encoded."
    )
    assert spec["paths"]["/radio/{id}"]["put"]["description"] == "Update a radio"
    assert spec["paths"]["/network/{id}"]["put"]["description"] == "Update a network"


def test_examples_correct_a_link_to_the_wrong_object(spec):
    assert _body(spec["paths"]["/radio/{id}"]["put"]) == {"$ref": "#/components/schemas/Radio"}
    assert _body(spec["paths"]["/network/{id}"]["put"]) == {"$ref": "#/components/schemas/Network"}


def test_a_request_shown_without_a_body_takes_none(spec):
    assert "requestBody" not in spec["paths"]["/network/reset"]["post"]


def test_the_values_free_shows_tell_what_an_input_looks_like(spec):
    copy = spec["paths"]["/files/{path}/copy"]["post"]
    assert copy["parameters"][0]["schema"] == {"type": "string", "examples": ["L0E="]}
    assert _body(copy)["properties"] == {
        "to": {"type": "string", "examples": ["L0I="]},
        "comment": {"type": "string"},
    }
    network = spec["paths"]["/network/{id}"]["put"]
    assert network["parameters"][0]["schema"]["examples"] == ["a:b"]


def test_yes_and_no_are_numbers_in_an_address(spec):
    _, hidden = spec["paths"]["/files/{path}"]["get"]["parameters"]
    assert (hidden["name"], hidden["in"]) == ("hidden", "query")
    assert hidden["schema"] == {"type": "integer", "enum": [0, 1]}
    assert hidden["description"] == "Show hidden files (1 for yes, 0 for no)"


def test_allowed_values_stay_with_the_property_they_belong_to(spec):
    config = spec["components"]["schemas"]["NetworkConfig"]["properties"]
    assert config["shared"] == {"type": "boolean", "description": "use the shared settings"}
    assert config["cipher"]["enum"] == ["wpa"]
    assert config["source"]["enum"] == [""]
    assert config["source"]["description"] == 'where from — Values: `""`: automatic'
    assert "enum" not in config["days"]
    assert config["days"]["description"] == "Values: `holidays`; `weekend`: two days"
