"""Parse the cached Freebox docs HTML into an intermediate representation (IR).

The IR is doc-shaped, not yet OpenAPI: a list of operations and a dict of named
schemas. ``build_openapi`` turns it into a real spec. Fully deterministic.

Robustness strategy: operation method/path come from the authoritative
``objects.inv`` (joined by HTML anchor), never guessed from rendered markup.
The HTML supplies descriptions, object references, and embedded example JSON.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from urllib.parse import parse_qsl, unquote

from bs4 import BeautifulSoup
from bs4.element import PageElement, Tag

from .common import HTML_DIR, IR_PATH, write_json
from .inventory import Inventory, load_inventory

PRIMITIVES = {
    "int": "integer",
    "integer": "integer",
    "uint": "integer",
    "int64": "integer",
    "long": "integer",
    "timestamp": "integer",
    "string": "string",
    "str": "string",
    "bool": "boolean",
    "boolean": "boolean",
    "enum": "string",
    "ipv4": "string",
    "ipv6": "string",
    "mac": "string",
    "dict": "object",
    "map": "object",
    "object": "object",
    "float": "number",
    "double": "number",
}
# Type tokens that carry an extra semantic hint we keep as OpenAPI `format`.
FORMAT_HINT = {"timestamp": "unix-timestamp", "ipv4": "ipv4", "ipv6": "ipv6", "mac": "mac"}

_VERSION_PREFIX = re.compile(r"^/api/(v\d+)/")
_RST_OBJ = re.compile(r":json:object:`(\w+)`")
_FIXED_ARRAY = re.compile(r"^(.*?)\[(\d+)\]$")
_OPEN_ARRAY = re.compile(r"^(.*?)\[\]$")
_STRING = r'"(?:\\.|[^"\\])*"'
_REQUEST_LINE = re.compile(r"^(?:GET|POST|PUT|PATCH|DELETE) (\S+) HTTP/\d")
_HEADING = re.compile(r"^h[1-6]$")
_PASSWORD = re.compile(r"(^|_)(password|key)$")
_EMPTY_QUOTES = re.compile(r"^(?:\u2018\u2019|\u201c\u201d|\"\"|'')(?=\s|$).*")


@dataclass
class TypeSpec:
    """Normalized type descriptor for a property (JSON-schema-ish, pre-OpenAPI)."""

    kind: str  # primitive | ref | array | object
    json_type: str | None = None  # for primitive/object: integer/string/.../object
    ref: str | None = None  # for ref: target object name
    format: str | None = None  # unix-timestamp / ipv4 / ipv6 / mac
    items: TypeSpec | None = None  # for array
    min_items: int | None = None
    max_items: int | None = None
    raw: str = ""  # original rendered type text (audit trail)

    def to_dict(self) -> dict:
        d: dict = {"kind": self.kind, "raw": self.raw}
        for k in ("json_type", "ref", "format", "min_items", "max_items"):
            v = getattr(self, k)
            if v is not None:
                d[k] = v
        if self.items is not None:
            d["items"] = self.items.to_dict()
        return d


@dataclass
class EnumValue:
    value: str
    description: str = ""


@dataclass
class Property:
    name: str
    type: dict  # TypeSpec.to_dict()
    description: str = ""
    readonly: bool = False
    writeonly: bool = False
    optional: bool = False
    enum: list[dict] = field(default_factory=list)


@dataclass
class Schema:
    name: str
    page: str
    description: str = ""
    properties: list[dict] = field(default_factory=list)


@dataclass
class Operation:
    operation_id: str
    method: str
    path: str  # version-stripped, e.g. "wifi/config/"
    path_doc: str  # as documented, e.g. "/api/v2/wifi/config/"
    doc_version_prefix: str | None  # "v2" / "v4" / None
    page: str
    anchor: str
    summary: str = ""
    introduction: str = ""
    description: str = ""
    path_params: list[str] = field(default_factory=list)
    query_params: list[str] = field(default_factory=list)
    listed_parameters: list[dict] = field(default_factory=list)
    referenced_objects: list[str] = field(default_factory=list)
    request_object: str | None = None
    response_object: str | None = None
    # Result resolution: every operation gets a concrete answer here.
    #   object | array | primitive | none | unknown
    response_kind: str = "unknown"
    response_inferred_schema: dict | None = None
    templated_alternatives: dict[str, str] = field(default_factory=dict)
    path_examples: dict[str, str] = field(default_factory=dict)
    example_request: object = None
    example_request_schema: dict | None = None
    example_request_form: bool = False
    example_response: object = None
    example_response_raw: str | None = None


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _clean_text(node: Tag | None) -> str:
    if node is None:
        return ""
    txt = node.get_text(" ", strip=True)
    return re.sub(r"\s+", " ", txt).strip()


def _prose(block: PageElement) -> str:
    """A block of a page as text, in which lists and tables stay readable."""
    if isinstance(block, Tag) and block.name in ("ul", "ol"):
        return ", ".join(_clean_text(item) for item in block.find_all("li"))
    if isinstance(block, Tag) and block.name == "table":
        rows = [[_clean_text(cell) for cell in row.find_all("td")] for row in block.find_all("tr")]
        return "; ".join(": ".join(cell for cell in row if cell) for row in rows if row)
    if isinstance(block, Tag) and block.name in ("blockquote", "div"):
        return "\n".join(text for text in map(_prose, block.children) if text)
    return re.sub(r"\s+", " ", block.get_text(" ", strip=True)).strip()


def _own_text(dd: Tag) -> str:
    """The text of a property, without the properties and tables nested under it."""
    nested = ("dl", "table")
    own = [_prose(el) for el in dd.children if not (isinstance(el, Tag) and el.name in nested)]
    return " ".join(text for text in own if text)


def _title(heading: Tag | None) -> str:
    return _clean_text(heading).rstrip("\u00b6").strip()


def introduction(dt: Tag) -> str:
    """What the page says between a heading and the command under it, warnings included."""
    blocks: list[str] = []
    for block in dt.parent.previous_siblings if dt.parent else ():
        if isinstance(block, Tag):
            if _HEADING.match(block.name) or block.name == "dl":
                break
            blocks.insert(0, _prose(block))
    return "\n".join(text for text in blocks if text)


def _linked_name(link: Tag) -> str:
    """The object a link points at: the part of its address after the ``#``."""
    return str(link.get("href") or "").partition("#")[2]


def operation_id(method: str, path: str) -> str:
    slug = path.strip("/")
    slug = slug.replace("{", "").replace("}", "")
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", slug).strip("_").lower()
    slug = re.sub(r"_+", "_", slug)
    return f"{method}_{slug}" if slug else method


def strip_version(path_doc: str) -> tuple[str, str | None]:
    m = _VERSION_PREFIX.match(path_doc)
    if m:
        return path_doc[m.end() :], m.group(1)
    return path_doc.lstrip("/"), None


def path_param_names(path: str) -> list[str]:
    return re.findall(r"\{([^}]+)\}", path)


def path_alternatives(path: str) -> dict[str, str]:
    """The paths that Free documents as one, e.g. ``[number,address]/{id}``, and their words."""
    choice = re.search(r"\[([^\]]+[,|][^\]]+)\]", path)
    if not choice:
        return {}
    words = [word.strip() for word in re.split(r"[,|]", choice.group(1))]
    return {path.replace(choice.group(0), word): word for word in words}


def path_examples(path: str, targets: list[str]) -> dict[str, str]:
    """What an example request puts in place of each ``{name}``, if it really is for this path."""
    shape = re.sub(r"\\\{\w+\\\}", "([^/]+)", re.escape(path.strip("/")))
    for target in targets:
        shown = strip_version(target)[0].partition("?")[0].strip("/")
        if found := re.fullmatch(shape, shown):
            values = [unquote(value) for value in found.groups()]
            return dict(zip(path_param_names(path), values, strict=True))
    return {}


def infer_schema(value: object, depth: int = 0) -> dict:
    """Infer a JSON Schema fragment from an example JSON value (for endpoints whose
    result is not a documented named object — logs, ad-hoc dicts, arrays)."""
    if depth > 6:
        return {}
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, int):
        return {"type": "integer"}
    if isinstance(value, float):
        return {"type": "number"}
    if isinstance(value, str):
        return {"type": "string"}
    if value is None:
        return {}
    if isinstance(value, list):
        items = infer_schema(value[0], depth + 1) if value else {}
        return {"type": "array", "items": items}
    if isinstance(value, dict):
        props = {k: infer_schema(v, depth + 1) for k, v in value.items()}
        return {"type": "object", "properties": props}
    return {}


def without_passwords(value: object) -> object:
    """An example as it can be shown: nobody should end up with a password that Free made up."""
    if isinstance(value, dict):
        kept = {name: inner for name, inner in value.items() if not _PASSWORD.search(name)}
        return {name: without_passwords(inner) for name, inner in kept.items()}
    return [without_passwords(item) for item in value] if isinstance(value, list) else value


def infer_inputs(body: object) -> dict:
    """The same for a request example, in which every field keeps the value that Free shows.

    It is often the only place where the documentation tells what a value looks like, for
    instance that the path of a file is written in base64.
    """
    schema = infer_schema(body)
    shown = without_passwords(body)
    for name, value in shown.items() if isinstance(shown, dict) else ():
        if value not in ("", [], {}, None):
            schema["properties"][name]["examples"] = [value]
    return schema


# --------------------------------------------------------------------------- #
# Property type parsing
# --------------------------------------------------------------------------- #
def _resolve_token(token: str, known_objects: set[str]) -> TypeSpec:
    token = token.strip()
    raw = token
    rst = _RST_OBJ.search(token)
    if rst:
        token = rst.group(1)
    base = token.strip()
    low = base.lower()
    if base in known_objects:
        return TypeSpec(kind="ref", ref=base, raw=raw)
    if low in PRIMITIVES:
        return TypeSpec(
            kind="primitive", json_type=PRIMITIVES[low], format=FORMAT_HINT.get(low), raw=raw
        )
    # Unknown bareword: if it is CamelCase it is most likely an (unlisted) object ref.
    if re.match(r"^[A-Z][A-Za-z0-9]+$", base):
        return TypeSpec(kind="ref", ref=base, raw=raw)
    # Fallback: treat as opaque string.
    return TypeSpec(kind="primitive", json_type="string", raw=raw or "unknown")


def parse_property_type(dt: Tag, known_objects: set[str]) -> TypeSpec:
    """The type of a property, from what the page writes after its name.

    A number of objects is only the most there can be: Free's own example changes one IPv6
    delegation out of eight.
    """
    descname = dt.find("code", class_="descname")
    # Walk dt children after descname, splitting modifiers (<em class=property>) out.
    type_parts: list[str] = []
    link_refs: list[str] = []
    array_marker = False
    started = descname is None
    for el in dt.children:
        if el is descname:
            started = True
            continue
        if not started:
            continue
        if isinstance(el, Tag):
            cls = el.get("class") or []
            if "headerlink" in cls:
                break
            if el.name == "em" and "property" in cls:
                continue  # modifier, handled separately below
            if el.name == "a" and "reference" in cls:
                link_refs.append(_linked_name(el) or _clean_text(el))
                type_parts.append(el.get_text())
                continue
            text = el.get_text()
            if "array of" in text.lower():
                array_marker = True
            type_parts.append(text)
        else:  # NavigableString
            text = str(el)
            if "array of" in text.lower():
                array_marker = True
            type_parts.append(text)

    type_expr = re.sub(r"\s+", " ", "".join(type_parts)).strip()
    # Prefer an explicit linked object reference for the item/base type.
    linked = link_refs[0] if link_refs else None

    # Array forms ----------------------------------------------------------
    if array_marker or "array of" in type_expr.lower():
        item_token = re.split(r"array of", type_expr, flags=re.IGNORECASE)[-1].strip(" []")
        item = (
            TypeSpec(kind="ref", ref=linked, raw=linked)
            if linked
            else _resolve_token(item_token, known_objects)
        )
        return TypeSpec(kind="array", items=item, raw=type_expr)

    fixed = _FIXED_ARRAY.match(type_expr)
    if fixed:
        base, n = fixed.group(1), int(fixed.group(2))
        item = (
            TypeSpec(kind="ref", ref=linked, raw=linked)
            if linked
            else _resolve_token(base, known_objects)
        )
        least = None if item.kind == "ref" else n
        return TypeSpec(kind="array", items=item, min_items=least, max_items=n, raw=type_expr)

    open_arr = _OPEN_ARRAY.match(type_expr)
    if open_arr:
        base = open_arr.group(1)
        item = (
            TypeSpec(kind="ref", ref=linked, raw=linked)
            if linked
            else _resolve_token(base, known_objects)
        )
        return TypeSpec(kind="array", items=item, raw=type_expr)

    if linked:
        return TypeSpec(kind="ref", ref=linked, raw=type_expr)
    return _resolve_token(type_expr, known_objects)


def _modifiers(dt: Tag) -> tuple[bool, bool, bool]:
    mod_text = " ".join(em.get_text() for em in dt.find_all("em", class_="property"))
    full = (dt.get_text() or "").lower()
    readonly = "read-only" in mod_text.lower() or "[ro]" in full
    writeonly = "write-only" in mod_text.lower() or "[wo]" in full
    optional = "option" in mod_text.lower()  # matches "Optionnal" (sic) and "Optional"
    return readonly, writeonly, optional


def _enum_table(dd: Tag | None) -> list[EnumValue]:
    """The allowed values of a property, from its own table and not from one nested deeper."""
    if dd is None:
        return []
    table = next((table for table in dd.find_all("table") if table.find_parent("dd") is dd), None)
    return _table_values(table)


def _named_section_values(dd: Tag, description: str) -> list[EnumValue]:
    """The values that the page lists once for several commands, in a section of their own.

    "The conflict resolution mode" of a copy or a move is explained under "Conflict resolution".
    """
    for heading in dd.find_all_previous(_HEADING):
        title = _title(heading).lower()
        if title and title in description.lower():
            return _table_values(heading.find_next_sibling("table"))
    return []


def _table_values(table: Tag | None) -> list[EnumValue]:
    out: list[EnumValue] = []
    for tr in table.select("tbody tr") if table else ():
        cells = tr.find_all("td")
        if not cells:
            continue
        value = _clean_text(cells[0])
        desc = _clean_text(cells[1]) if len(cells) > 1 else ""
        if value:
            value = _EMPTY_QUOTES.sub("", value)
            out.append(EnumValue(value=value, description=desc))
    return out


def parse_property(dl: Tag, known_objects: set[str]) -> Property:
    dt = dl.find("dt", recursive=False)
    dd = dl.find("dd", recursive=False)
    code = dt.find("code", class_="descname") if dt else None
    name = _clean_text(code) if code else "?"
    tspec = (
        parse_property_type(dt, known_objects)
        if dt
        else TypeSpec(kind="primitive", json_type="string")
    )
    if name.endswith("[]"):
        name, tspec = name.removesuffix("[]"), TypeSpec(kind="array", items=tspec, raw=name)
    readonly, writeonly, optional = _modifiers(dt) if dt else (False, False, False)
    enums = _enum_table(dd)
    desc = _own_text(dd) if dd else ""
    return Property(
        name=name,
        type=tspec.to_dict(),
        description=desc,
        readonly=readonly,
        writeonly=writeonly,
        optional=optional,
        enum=[asdict(e) for e in enums],
    )


def extract_error_codes(soup: BeautifulSoup) -> list[dict]:
    """Extract per-section error codes from any 'error_code | Description' table."""
    out: list[dict] = []
    seen: set[str] = set()
    for table in soup.find_all("table"):
        headers = [th.get_text(" ", strip=True).lower() for th in table.select("thead th")]
        if not headers or "error" not in headers[0].replace("_", " "):
            continue
        if table.find_parent("dl", class_="property"):
            continue
        for tr in table.select("tbody tr"):
            cells = tr.find_all("td")
            if not cells:
                continue
            code = _clean_text(cells[0])
            desc = _clean_text(cells[1]) if len(cells) > 1 else ""
            if code and code not in seen:
                seen.add(code)
                out.append({"code": code, "description": desc})
    return out


def parse_object(dl: Tag, page: str, known_objects: set[str]) -> Schema:
    dt = dl.find("dt", recursive=False)
    dd = dl.find("dd", recursive=False)
    name = str(dt.get("id") or "") if dt else ""
    name = name or _clean_text(dt.find("code") if dt else None)
    # Object-level description: a <p> immediately preceding the dl, if any.
    desc = ""
    prev = dl.find_previous_sibling("p")
    if prev:
        desc = _clean_text(prev)
    props: list[Property] = []
    if dd:
        for pdl in dd.find_all("dl", class_="property"):
            # only direct-ish properties; nested ones are captured too (depth-1 rare cases)
            props.append(parse_property(pdl, known_objects))
    return Schema(name=name, page=page, description=desc, properties=[asdict(p) for p in props])


# --------------------------------------------------------------------------- #
# Operation parsing
# --------------------------------------------------------------------------- #
def load_example(text: str) -> object:
    """Parse a documentation example as JSON, forgiving what the docs write by hand.

    The examples carry comments, long lists cut short with ``[ ... ]``, stray trailing commas,
    names without quotes and, once, a missing comma between two members. Each is only repaired
    when strict parsing fails, and never inside a string. Returns None when the text still is
    not JSON.
    """
    attempts = (
        lambda source: source,
        lambda source: re.sub(
            rf"({_STRING})|/\*.*?\*/|//[^\n]*",
            lambda found: found.group(1) or "",
            source,
            flags=re.DOTALL,
        ),
        lambda source: re.sub(
            rf"({_STRING})|(:\s*)?\[\s*\.\.\.\s*\]|\.\.\.",
            lambda found: found.group(1) or (f"{found.group(2)}[]" if found.group(2) else ""),
            source,
        ),
        lambda source: re.sub(
            rf"({_STRING})|,(\s*[}}\]])",
            lambda found: found.group(1) or found.group(2),
            source,
        ),
        lambda source: re.sub(
            rf"({_STRING})|([{{,\n]\s*)([A-Za-z_]\w*)(?=\s*:)",
            lambda found: found.group(1) or f'{found.group(2)}"{found.group(3)}"',
            source,
        ),
        lambda source: re.sub(
            rf"({_STRING}|[\d}}\]]|true|false|null)(\s*\n\s*)(?={_STRING}\s*:)", r"\1,\2", source
        ),
    )
    for repair in attempts:
        text = repair(text)
        try:
            return json.loads(text)
        except ValueError:
            continue
    return None


def request_body_in_http(raw: str) -> tuple[object, bool]:
    """Read the body of an HTTP request example, after the blank line that ends its headers.

    Returns (body, is_form). The body is None for a response, or for a request without one.
    """
    head, _, body = raw.strip().partition("\n\n")
    body = body.strip()
    if not body or not _REQUEST_LINE.match(head):
        return None, False
    if re.match(r"^\w+=", body):
        return dict(parse_qsl("".join(body.split()), keep_blank_values=True)), True
    return load_example(body), False


@dataclass
class Examples:
    """What the examples of one operation show: every request body, and the first response."""

    requests: list[object] = field(default_factory=list)
    targets: list[str] = field(default_factory=list)
    has_body: bool = False
    form: bool = False
    response: object = None
    response_raw: str | None = None

    @property
    def request(self) -> object:
        return self.requests[0] if self.requests else None

    @property
    def without_body(self) -> bool:
        """Whether Free shows this request being sent, and shows it empty."""
        return bool(self.targets) and not self.has_body

    @property
    def request_fields(self) -> dict:
        """Every field any request example uses, since alternatives often show different ones."""
        fields: dict = {}
        for body in self.requests:
            if isinstance(body, dict):
                fields = {**body, **fields}
        return fields

    @property
    def response_fields(self) -> dict:
        """The fields of the answer, or of its first entry when it is a list."""
        result = self.response.get("result") if isinstance(self.response, dict) else None
        if isinstance(result, list) and result:
            result = result[0]
        return result if isinstance(result, dict) else {}


def _example_blocks(dd: Tag) -> Examples:
    """Collect the request bodies and the first response from an operation's examples.

    A request body is either in the HTTP example itself, after the headers, or in a separate
    JSON block that follows it.
    """
    examples = Examples()
    mode = None
    for el in dd.descendants:
        if not isinstance(el, Tag):
            continue
        if el.name in ("p", "strong"):
            t = el.get_text(" ", strip=True).lower()
            if "example request" in t:
                mode = "request"
            elif "example response" in t:
                mode = "response"
        cls = el.get("class") or []
        pre = el.find("pre") if any(c.startswith("highlight-") for c in cls) else None
        if not pre:
            continue
        raw = pre.get_text()
        if "highlight-http" in cls:
            if request_line := _REQUEST_LINE.match(raw.strip()):
                examples.targets.append(request_line.group(1))
                examples.has_body |= "\n\n" in raw.strip()
            body, is_form = request_body_in_http(raw)
            if body is not None:
                examples.requests.append(body)
                examples.form = examples.form or is_form
        elif "highlight-javascript" in cls or "highlight-json" in cls:
            if mode == "request":
                examples.has_body = True
                body = load_example(raw)
                if body is not None:
                    examples.requests.append(body)
            elif mode == "response" and examples.response is None:
                examples.response = load_example(raw)
                if examples.response is None:
                    examples.response_raw = raw.strip()[:4000]
    return examples


def listed_parameters(dd: Tag, path: str, known_objects: set[str]) -> list[Property]:
    """The inputs an operation spells out in a "Parameters:" list, except those in its path."""
    listed: list[Property] = []
    for item in dd.select("table.field-list li"):
        name, kind = _clean_text(item.find("strong")), _clean_text(item.find("em"))
        if not name or not kind or name in path_param_names(path):
            continue
        array = _OPEN_ARRAY.match(kind)
        value = _resolve_token(array.group(1) if array else kind, known_objects)
        description = _clean_text(item).partition(" \u2013 ")[2]
        values = _named_section_values(dd, description) if kind == "enum" else []
        listed.append(
            Property(
                name=name,
                type=(TypeSpec(kind="array", items=value, raw=kind) if array else value).to_dict(),
                description=description,
                enum=[asdict(value) for value in values],
            )
        )
    return listed


def documented_shape(type_spec: dict) -> str:
    """Whether a documented type is an object, an array or a plain value."""
    if type_spec["kind"] in ("ref", "array"):
        return "object" if type_spec["kind"] == "ref" else "array"
    return "object" if type_spec.get("json_type") == "object" else "value"


def example_shapes(fields: dict) -> dict[str, str]:
    """The same for the values of an example."""
    containers = {dict: "object", list: "array"}
    return {name: containers.get(type(value), "value") for name, value in fields.items()}


def object_with_every_field(
    sent: dict[str, str],
    returned: dict[str, str],
    linked: str | None,
    objects: dict[str, dict[str, str]],
) -> str | None:
    """The documented object a request follows: the one that has every field being sent.

    Fields are compared by name and by shape. The prose usually links to the object, but some
    operations link to another one in passing, and others follow one described right above them
    without linking to it. So the examples decide when a single object has every field of both
    the request and its answer. The link does otherwise, if that object has what is sent.
    """
    if not sent:
        return linked
    matches = [name for name, fields in objects.items() if sent.items() <= fields.items()]
    exact = [name for name in matches if returned.items() <= objects[name].items()]
    if len(exact) == 1:
        return exact[0]
    if linked in matches:
        return linked
    return matches[0] if len(matches) == 1 else None


def followed_object(
    sent: dict[str, str],
    returned: dict[str, str],
    linked: str | None,
    objects: dict[str, dict[str, str]],
) -> str | None:
    """The documented object an example follows, or failing that the one the prose links to.

    That is still the best description when the example has a field that the object lacks, but
    not when they have nothing in common: then the prose only mentions it.
    """
    exact = object_with_every_field(sent, returned, linked, objects)
    shared = sent.keys() & objects.get(linked or "", {}).keys()
    return exact or (linked if shared or not sent else None)


def _referenced_objects(dd: Tag, known_objects: set[str]) -> list[str]:
    refs: list[str] = []
    # Only look at prose before the first example block.
    for el in dd.descendants:
        if isinstance(el, Tag):
            cls = el.get("class") or []
            if "highlight-http" in cls or "highlight-javascript" in cls:
                break
            if el.name == "a" and "reference" in cls:
                frag = _linked_name(el)
                if frag in known_objects and frag not in refs:
                    refs.append(frag)
    return refs


def _all_object_refs(dd: Tag, known_objects: set[str]) -> list[str]:
    """Every documented-object reference anywhere in the dd, in document order."""
    refs: list[str] = []
    for a in dd.find_all("a", class_="reference"):
        frag = _linked_name(a)
        if frag in known_objects and frag not in refs:
            refs.append(frag)
    return refs


def answer_shape(
    method: str, answer: object, linked: str | None, objects: dict[str, dict[str, str]]
) -> tuple[str, str | None, dict | None]:
    """What an operation returns: its kind, and a documented object or an inferred schema.

    The example answer decides, because the prose sometimes links to another object. Without an
    example there is only the link, and without a link the answer stays unknown.
    """
    if not isinstance(answer, dict):
        if linked:
            return "object", linked, None
        return "unknown" if method == "get" else "none", None, None
    result = answer.get("result")
    if result is None:
        return "none", None, None
    kind = {list: "array", dict: "object"}.get(type(result), "primitive")
    entry = result[0] if isinstance(result, list) and result else result
    name = linked if entry == [] or entry == {} else None
    if isinstance(entry, dict) and entry:
        name = followed_object(example_shapes(entry), {}, linked, objects)
    return kind, name, None if name else infer_schema(result)


def _query_from_example(dd: Tag) -> list[str]:
    http = dd.find("div", class_="highlight-http")
    if not http:
        return []
    first_line = http.get_text("\n").strip().splitlines()[0] if http.get_text().strip() else ""
    m = re.search(r"\?(\S+)\s", first_line + " ")
    if not m:
        return []
    qs = m.group(1)
    return [kv.split("=")[0] for kv in qs.split("&") if kv]


def parse_operation(
    dt: Tag, inv_op, known_objects: set[str], objects_by_page: dict[str, dict[str, dict[str, str]]]
) -> Operation:
    """Everything a page says about one operation.

    The heading right above says what it does: the prose is often missing, and sometimes copied
    from another operation. A list of parameters says everything the request takes, so only an
    object that has all of them describes it better.
    """
    dd = dt.find_next_sibling("dd")
    path_doc = inv_op.path
    path, vprefix = strip_version(path_doc)
    refs = _referenced_objects(dd, known_objects) if dd else []
    summary = ""
    description = ""
    if dd:
        # Collect prose <p> up to the first example block, skipping the example
        # labels themselves ("Example request:", an HTTP line, ...) so they never
        # become the operation's summary/description.
        prose = []
        for p in dd.find_all("p", recursive=False):
            t = _clean_text(p)
            low = t.lower().lstrip("* ")
            if low.startswith(("example", "http/")) or "http/1.1" in low:
                break
            if t:
                prose.append(t)
        summary = prose[0] if prose else ""
        description = " ".join(prose).strip()
    summary = _title(dt.find_previous(_HEADING)) or summary
    examples = _example_blocks(dd) if dd else Examples()

    method = inv_op.method
    all_refs = _all_object_refs(dd, known_objects) if dd else []
    described = {
        name: fields
        for page, objects in objects_by_page.items()
        for name, fields in objects.items()
        if page == inv_op.page or name in all_refs
    }
    kind, response_object, inferred = answer_shape(
        method, examples.response, next(iter(refs + all_refs), None), described
    )

    listed = listed_parameters(dd, path, known_objects) if dd else []

    request_object = None
    if method in ("put", "post") and (listed or not examples.without_body):
        sent = {parameter.name: documented_shape(parameter.type) for parameter in listed}
        sent |= example_shapes(examples.request_fields)
        follow = object_with_every_field if listed else followed_object
        request_object = follow(
            sent, example_shapes(examples.response_fields), refs[0] if refs else None, described
        )

    return Operation(
        operation_id=operation_id(method, path),
        method=method,
        path=path,
        path_doc=path_doc,
        doc_version_prefix=vprefix,
        page=inv_op.page,
        anchor=inv_op.anchor,
        summary=summary,
        introduction=introduction(dt),
        description=description,
        path_params=path_param_names(path),
        query_params=_query_from_example(dd) if dd else [],
        listed_parameters=[asdict(parameter) for parameter in listed],
        referenced_objects=all_refs,
        request_object=request_object,
        response_object=response_object,
        response_kind=kind,
        response_inferred_schema=inferred,
        templated_alternatives=path_alternatives(path),
        path_examples=path_examples(path, examples.targets),
        example_request=examples.request,
        example_request_schema=(
            infer_inputs(examples.request_fields or examples.request) if examples.requests else None
        ),
        example_request_form=examples.form,
        example_response=examples.response,
        example_response_raw=examples.response_raw,
    )


# --------------------------------------------------------------------------- #
# Driver
# --------------------------------------------------------------------------- #
def blank_copied_sentences(operations: list[dict]) -> None:
    """Drop a sentence that stands under several operations, whose headings are right.

    It was copied from one to the others, and is wrong for all but one of them: "Update the
    current LanConfig" for the DMZ.
    """
    copies = Counter(op["description"].rstrip(".") for op in operations)
    for op in operations:
        if copies[op["description"].rstrip(".")] > 1:
            op["description"] = ""


def recognize_lists(operations: list[dict]) -> None:
    """Note that a path answers with a list when one entry of it is read by its identifier.

    The example for "the collection of all Download tasks" shows a single task, and some other
    lists have no example at all.
    """
    reads = {op["path"].strip("/"): op for op in operations if op["method"] == "get"}
    for path, entry in reads.items():
        parent, _, last = path.rpartition("/")
        listing = reads.get(parent)
        if listing and last.startswith("{") and listing["response_kind"] != "array":
            shown = listing["response_inferred_schema"]
            listing["response_kind"] = "array"
            listing["response_object"] = listing["response_object"] or entry["response_object"]
            listing["response_inferred_schema"] = shown and {"type": "array", "items": shown}


def build_ir(inv: Inventory) -> dict:
    known_objects = {o.name for o in inv.objects}
    # group inventory operations by page
    ops_by_page: dict[str, list] = {}
    for op in inv.operations:
        ops_by_page.setdefault(op.page, []).append(op)

    operations: list[dict] = []
    schemas: dict[str, dict] = {}
    sections: dict[str, dict] = {}

    # Objects/ops with an empty page in the inventory live on the root index page
    # (e.g. APIResponse, the WebSocket* protocol objects).
    pages = sorted({o.page for o in inv.operations} | {o.page for o in inv.objects})
    soups: dict[str, BeautifulSoup] = {}
    objects_by_page: dict[str, dict[str, dict[str, str]]] = defaultdict(lambda: defaultdict(dict))
    for page in pages:
        html_name = page if page else "index"
        html_file = HTML_DIR / f"{html_name}.html"
        if not html_file.exists():
            continue
        soup = soups[page] = BeautifulSoup(html_file.read_text(), "html.parser")
        title_tag = soup.find("h1")
        sections[page or "index"] = {
            "slug": page or "index",
            "title": (_clean_text(title_tag).rstrip("¶").strip() if title_tag else page),
            "error_codes": extract_error_codes(soup),
        }

        # objects (an object may be documented across several dl.object blocks,
        # e.g. VPNClientConfig base fields + variant fields — merge their properties)
        for dl in soup.select("dl.object"):
            schema = parse_object(dl, page, known_objects)
            if not schema.name:
                continue
            sd = asdict(schema)
            for p in sd["properties"]:
                objects_by_page[page][schema.name].setdefault(
                    p["name"], documented_shape(p["type"])
                )
            if schema.name in schemas:
                existing = schemas[schema.name]
                have = {p["name"] for p in existing["properties"]}
                for p in sd["properties"]:
                    if p["name"] not in have:
                        existing["properties"].append(p)
                        have.add(p["name"])
                if not existing.get("description") and sd.get("description"):
                    existing["description"] = sd["description"]
            else:
                schemas[schema.name] = sd

    # operations, once every object is known
    for page, soup in soups.items():
        for inv_op in ops_by_page.get(page, []):
            dt = soup.find("dt", id=inv_op.anchor)
            if dt is None:
                # anchor not found in HTML — keep a stub from inventory so nothing is lost
                path, vprefix = strip_version(inv_op.path)
                operations.append(
                    asdict(
                        Operation(
                            operation_id=operation_id(inv_op.method, path),
                            method=inv_op.method,
                            path=path,
                            path_doc=inv_op.path,
                            doc_version_prefix=vprefix,
                            page=page,
                            anchor=inv_op.anchor,
                            summary="(anchor not found in HTML)",
                            path_params=path_param_names(path),
                        )
                    )
                )
                continue
            operations.append(asdict(parse_operation(dt, inv_op, known_objects, objects_by_page)))

    blank_copied_sentences(operations)
    recognize_lists(operations)
    operations.sort(key=lambda o: (o["page"], o["path"], o["method"]))
    return {
        "doc_version": inv.version,
        "project": inv.project,
        "counts": {
            "operations": len(operations),
            "schemas": len(schemas),
            "properties": sum(len(s["properties"]) for s in schemas.values()),
            "error_codes": sum(len(s["error_codes"]) for s in sections.values()),
        },
        "sections": sections,
        "operations": operations,
        "schemas": schemas,
    }


def main() -> int:
    inv = load_inventory()
    ir = build_ir(inv)
    write_json(IR_PATH, ir)

    print(f"doc_version={ir['doc_version']}")
    print(f"operations: parsed={ir['counts']['operations']} inventory={len(inv.operations)}")
    print(f"schemas:    parsed={ir['counts']['schemas']} inventory={len(inv.objects)}")
    print(f"properties: parsed={ir['counts']['properties']} inventory={len(inv.properties)}")

    # completeness check vs the authoritative inventory
    inv_props = {(p.object, p.path) for p in inv.properties}
    parsed_props = {(name, p["name"]) for name, s in ir["schemas"].items() for p in s["properties"]}
    missing_objs = [o.name for o in inv.objects if o.name not in ir["schemas"]]
    missing_props = sorted(inv_props - parsed_props)
    print(f"MISSING objects:    {len(missing_objs)} {missing_objs if missing_objs else ''}")
    print(f"MISSING properties: {len(missing_props)} {missing_props[:10] if missing_props else ''}")

    # response resolution coverage
    kinds = Counter(o["response_kind"] for o in ir["operations"])
    unknown = [o["operation_id"] for o in ir["operations"] if o["response_kind"] == "unknown"]
    print(f"response_kind: {dict(kinds)}")
    print(f"UNKNOWN response ops: {len(unknown)}")
    for oid in unknown:
        print("   ?", oid)

    # unresolved object refs
    refs = set()
    for s in ir["schemas"].values():
        for p in s["properties"]:
            t = p["type"]
            for tt in (t, t.get("items") or {}):
                if isinstance(tt, dict) and tt.get("ref"):
                    refs.add(tt["ref"])
    for o in ir["operations"]:
        if o["response_object"]:
            refs.add(o["response_object"])
        if o["request_object"]:
            refs.add(o["request_object"])
    unresolved = sorted(r for r in refs if r not in ir["schemas"])
    print(
        f"object refs used: {len(refs)}; unresolved (no schema): {len(unresolved)} {unresolved[:20]}"
    )
    print(f"IR -> {IR_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
