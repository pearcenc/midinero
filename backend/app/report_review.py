"""The report safety review: a pure gate on a report document (#0369).

``review(html, manifest)`` parses a report the way the browser will and returns
line-numbered findings. A ``block`` finding refuses a document; a ``warn``
identifies a presentation concern. This pure gate explains refusals. Serving
model-authored code also requires an independently enforced browser sandbox
and CSP; review alone is not an isolation boundary.

The parsers are the browser's grammars, not regular expressions: justhtml is an
HTML5-conformant tree builder that keeps each node's source line, tree-sitter's
JavaScript grammar reads every inline script and event-handler attribute, and
tinycss2 tokenizes every stylesheet and ``style`` attribute. A script the
grammar cannot parse is a ``block``, because code the review cannot see through
is not a pass.

The only resources a report may load are the files of the runtime manifest
(supplied by the caller), each from the tag of its own kind, plus
``data:`` images and fonts. Everything else that could reach the network or
leave the page is a ``block``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Literal

import tinycss2
import tree_sitter_javascript
from justhtml import JustHTML
from justhtml.dom import Element, Template, Text
from tree_sitter import Language, Node, Parser

Level = Literal["block", "warn"]
FileKind = Literal["script", "stylesheet", "image", "font"]

#: A report is one document under this many UTF-8 bytes.
MAX_REPORT_BYTES: Final = 1_000_000

#: Where the runtime is served; every manifest path starts with it.
RUNTIME_PREFIX: Final = "/report-runtime/"

_JS: Final = Language(tree_sitter_javascript.language())

# ``data:`` URLs a report may embed, by the kind of load that reads them.
_DATA_IMAGE_TYPES: Final = frozenset(
    {"image/png", "image/jpeg", "image/gif", "image/webp", "image/svg+xml"}
)
_DATA_FONT_TYPES: Final = frozenset(
    {"font/woff2", "font/woff", "font/ttf", "font/otf", "application/font-woff"}
)

# Elements that load, embed, submit, or redirect, whatever their attributes.
_FORBIDDEN_ELEMENTS: Final = frozenset(
    {
        "iframe",
        "frame",
        "frameset",
        "object",
        "embed",
        "applet",
        "base",
        "form",
        "portal",
        "fencedframe",
        "audio",
        "video",
        "source",
        "track",
        "bgsound",
    }
)

# Attributes that make the browser fetch or navigate. ``href`` and
# ``xlink:href`` are handled by element, the rest by what they load.
_IMAGE_ATTRIBUTES: Final = frozenset(
    {"src", "background", "poster", "lowsrc", "dynsrc"}
)
_NEVER_ATTRIBUTES: Final = frozenset(
    {
        "action",
        "formaction",
        "ping",
        "manifest",
        "codebase",
        "archive",
        "classid",
        "attributionsrc",
        "srcdoc",
        "srcset",
        "imagesrcset",
    }
)
_SVG_ANIMATIONS: Final = frozenset(
    {"animate", "set", "animatemotion", "animatetransform"}
)
_SVG_IMAGE_LOADERS: Final = frozenset({"image", "feimage"})

# JavaScript types the browser runs as a classic script; ``application/json``
# is an inert data block. Anything else is refused rather than guessed at.
_CLASSIC_SCRIPT_TYPES: Final = frozenset(
    {"", "text/javascript", "application/javascript", "application/ecmascript"}
)
_JSON_SCRIPT_TYPES: Final = frozenset({"application/json"})

# One rule per API family: the identifier, member or literal key is refused
# wherever it appears, because aliasing makes "only on window" unenforceable.
_BLOCKED_NAMES: Final[Mapping[str, tuple[str, str]]] = {
    **dict.fromkeys(
        (
            "fetch",
            "XMLHttpRequest",
            "WebSocket",
            "WebSocketStream",
            "EventSource",
            "sendBeacon",
            "WebTransport",
            "importScripts",
            "Worker",
            "SharedWorker",
            "serviceWorker",
            "RTCPeerConnection",
            "webkitRTCPeerConnection",
            "RTCDataChannel",
            "Image",
            "Audio",
            "FontFace",
            "navigation",
            "openDatabase",
        ),
        ("js.network", "a report may not reach the network"),
    ),
    **dict.fromkeys(
        (
            "location",
            "open",
            "opener",
            "frames",
            "defaultView",
            "contentWindow",
            "contentDocument",
            "write",
            "writeln",
            "showModalDialog",
            "postMessage",
        ),
        ("js.escape", "a report may not navigate or reach another window"),
    ),
    **dict.fromkeys(
        (
            "cookie",
            "cookieStore",
            "localStorage",
            "sessionStorage",
            "indexedDB",
            "caches",
        ),
        ("js.storage", "a report may not use cookies or storage"),
    ),
    **dict.fromkeys(
        ("print", "alert", "confirm", "prompt"),
        ("js.dialog", "the pane prints the report and a report shows no dialogs"),
    ),
    **dict.fromkeys(
        (
            "eval",
            "Function",
            "constructor",
            "__proto__",
            "execScript",
            "Reflect",
            "getOwnPropertyDescriptor",
            "getOwnPropertyDescriptors",
            "__defineGetter__",
            "__lookupGetter__",
        ),
        ("js.dynamic_code", "a report may not compile code at run time"),
    ),
    **dict.fromkeys(
        (
            "src",
            "href",
            "srcset",
            "srcdoc",
            "action",
            "formAction",
            "ping",
            "poster",
            "createAttribute",
            "createAttributeNS",
            "setAttributeNode",
            "setAttributeNodeNS",
        ),
        ("js.url_property", "runtime files load by tag, never from script"),
    ),
}

# The window's own names. As a bare identifier each one is the window (or a
# window); a local variable spelled the same is refused too, and the finding
# says to rename it.
_WINDOW_NAMES: Final = frozenset({"top", "parent", "self", "window", "globalThis"})
# Objects whose properties are the global scope: no computed key on them.
_GLOBAL_OBJECTS: Final = frozenset(
    {"window", "self", "globalThis", "document", "navigator", "frames", "top", "parent"}
)
# Of the blocked names, those a quoted string may also spell: the others are
# ordinary data words (``"open"``, ``"print"``) a label could hold.
_BLOCKED_STRINGS: Final = frozenset(
    {
        "fetch",
        "XMLHttpRequest",
        "WebSocket",
        "EventSource",
        "sendBeacon",
        "importScripts",
        "serviceWorker",
        "eval",
        "Function",
        "constructor",
        "__proto__",
        "cookie",
        "localStorage",
        "sessionStorage",
        "indexedDB",
        "postMessage",
        "location",
        "opener",
        "srcdoc",
        "src",
        "href",
        "srcset",
        "setAttribute",
        "setAttributeNS",
    }
)
_URL_ATTRIBUTE_NAMES: Final = frozenset(
    {
        "src",
        "href",
        "xlink:href",
        "srcset",
        "imagesrcset",
        "srcdoc",
        "action",
        "formaction",
        "ping",
        "poster",
        "background",
        "data",
        "codebase",
        "style",
    }
)
_CREATE_FORBIDDEN: Final = _FORBIDDEN_ELEMENTS | {"script", "link", "meta", "img"}

_URL_SHAPED = re.compile(r"(?i)\b(?:https?|wss?|ftp):/{0,2}|^\s*//[^/\s]")
_URL_BUILD = re.compile(
    r"(?i)(?:https?|wss?|ftp|blob|javascript)\s*:|data:[a-z-]+/|(?:^|[\s'\"(=:])//[\w.-]"
    r"|^\s*/api\b"
)
_DANGEROUS_SCHEME = re.compile(
    r"(?i)^\s*(?:javascript|vbscript)\s*:|data\s*:\s*text/html"
)
_MARKUP_IN_STRING = re.compile(
    r"(?i)<\s*(?:script|iframe|frame|object|embed|link|base|form|meta|portal|audio"
    r"|video|source|track|img|image|use|a)\b"
    r"|\b(?:src|href|srcset|srcdoc|action|formaction|ping|poster|background)\s*="
    r"|\bon[a-z]+\s*="
    r"|url\s*\(\s*['\"]?(?!#)"
)
_AMOUNT = re.compile(r"(?<![\w$])[-−]?\$\s?\d[\d,]*(?:\.\d+)?")


@dataclass(frozen=True, slots=True)
class RuntimeFile:
    """One pre-allowed runtime file, as the manifest lists it."""

    path: str
    kind: FileKind
    description: str = ""
    library: str | None = None
    version: str | None = None
    provides: str | None = None
    sha256: str | None = None


@dataclass(frozen=True, slots=True)
class Manifest:
    """The single allowlist of loadable paths, keyed by exact path."""

    files: tuple[RuntimeFile, ...] = ()

    def kind_of(self, path: str) -> FileKind | None:
        for runtime_file in self.files:
            if runtime_file.path == path:
                return runtime_file.kind
        return None

    @classmethod
    def from_json(cls, data: object) -> Manifest:
        """Build from ``manifest.json``; an entry outside the prefix is dropped."""
        if not isinstance(data, Mapping):
            return cls()
        entries = data.get("files")
        if not isinstance(entries, list):
            return cls()
        files: list[RuntimeFile] = []
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            path, kind = entry.get("path"), entry.get("kind")
            if (
                not isinstance(path, str)
                or not _is_runtime_path(path)
                or kind not in ("script", "stylesheet", "image", "font")
            ):
                continue
            files.append(
                RuntimeFile(
                    path=path,
                    kind=kind,
                    description=str(entry.get("description") or ""),
                    library=_optional_str(entry.get("library")),
                    version=_optional_str(entry.get("version")),
                    provides=_optional_str(entry.get("provides")),
                    sha256=_optional_str(entry.get("sha256")),
                )
            )
        return cls(files=tuple(files))


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _is_runtime_path(path: str) -> bool:
    """A root-relative runtime path with nothing a URL parser would rewrite."""
    rest = path.removeprefix(RUNTIME_PREFIX)
    return (
        path.startswith(RUNTIME_PREFIX)
        and bool(rest)
        and re.fullmatch(r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*", rest) is not None
        and ".." not in rest.split("/")
    )


@dataclass(frozen=True, slots=True)
class Finding:
    """One review result: the rule broken, where, and how to fix it."""

    level: Level
    rule: str
    line: int
    message: str

    def as_dict(self) -> dict[str, object]:
        return {
            "level": self.level,
            "rule": self.rule,
            "line": self.line,
            "message": self.message,
        }


def blocked(findings: Iterable[Finding]) -> bool:
    return any(finding.level == "block" for finding in findings)


@dataclass
class _Collector:
    manifest: Manifest
    findings: list[Finding] = field(default_factory=list)
    seen: set[tuple[str, int, str]] = field(default_factory=set)

    def add(self, level: Level, rule: str, line: int, message: str) -> None:
        key = (rule, line, message)
        if key in self.seen:
            return
        self.seen.add(key)
        self.findings.append(Finding(level, rule, max(line, 1), message))

    def block(self, rule: str, line: int, message: str) -> None:
        self.add("block", rule, line, message)

    def warn(self, rule: str, line: int, message: str) -> None:
        self.add("warn", rule, line, message)


def review(html: str, manifest: Manifest) -> list[Finding]:
    """Every finding for ``html`` against ``manifest``, ordered by line."""
    size = len(html.encode("utf-8"))
    if size > MAX_REPORT_BYTES:
        return [
            Finding(
                "block",
                "structure.size",
                1,
                f"the report is {size} bytes; the limit is {MAX_REPORT_BYTES}. "
                "Aggregate the data before embedding it.",
            )
        ]
    collector = _Collector(manifest)
    document = JustHTML(html, track_node_locations=True, sanitize=False)
    _check_structure(document, html, collector)
    for element in _elements(document.root):
        _check_element(element, collector)
    return sorted(collector.findings, key=lambda f: (f.line, f.level != "block"))


def head_insertion_offset(html: str) -> int | None:
    """The offset just after the literal ``<head>`` tag, or ``None``.

    The frame injects its stylesheet and bridge there, on the same line, so the
    document's line numbers still match ``report_read``.
    """
    document = JustHTML(html, track_node_locations=True, sanitize=False)
    head = _explicit(document, html, "head")
    if head is None:
        return None
    offset = head.origin_offset
    assert offset is not None
    return offset + len("<head>")


# ---- structure ----------------------------------------------------------------


def _explicit(document: JustHTML, html: str, tag: str) -> Element | None:
    """The document's ``tag`` element when the source wrote it, else ``None``.

    ``<head>`` must be exactly that, with no attributes, so the injection point
    is unambiguous.
    """
    # The tree builder always creates html, head and body, so one is found.
    element = next(
        e
        for e in _elements(document.root, into_templates=False)
        if e.name == tag and e.namespace == "html"
    )
    offset = element.origin_offset
    if offset is None:
        return None
    written = html[offset : offset + len(tag) + 2].lower()
    if tag == "head":
        return element if written == "<head>" else None
    return element if written.startswith(f"<{tag}") else None


def _check_structure(document: JustHTML, html: str, out: _Collector) -> None:
    children = list(document.root.children or [])
    if not any(getattr(child, "name", None) == "!doctype" for child in children):
        out.block(
            "structure.doctype",
            1,
            "the report must begin with <!doctype html>.",
        )
    for tag in ("html", "body"):
        if _explicit(document, html, tag) is None:
            out.block(
                f"structure.{tag}",
                1,
                f"the report must contain an explicit <{tag}> element.",
            )
    head = _explicit(document, html, "head")
    if head is None:
        out.block(
            "structure.head",
            1,
            "the report must contain a literal <head> tag with no attributes; "
            "the pane injects its stylesheet and bridge right after it.",
        )
    else:
        head_end = (head.origin_offset or 0) + len("<head>")
        for node in _nodes(document.root):
            offset = node.origin_offset
            if offset is None or offset >= head_end:
                continue
            if isinstance(node, Element) and node.name in {"html", "head"}:
                continue
            if isinstance(node, Element | Text):
                out.block(
                    "structure.head_first",
                    _line(node),
                    "content appears before <head>; nothing may come before "
                    "<head> except <!doctype html> and <html>.",
                )
    if not any(element.name == "title" for element in _elements(document.root, False)):
        out.warn(
            "structure.title",
            1,
            "the report has no <title>; the pane uses it as the report's name.",
        )


# ---- the element walk -----------------------------------------------------------


def _elements(root: Any, into_templates: bool = True) -> Iterator[Element]:
    """Every element in document order, through template contents."""
    for child in list(getattr(root, "children", None) or []):
        if isinstance(child, Element):
            yield child
            if into_templates and isinstance(child, Template):
                yield from _elements(child.template_content, into_templates)
            yield from _elements(child, into_templates)


def _nodes(root: Any) -> Iterator[Any]:
    """Every node below ``root`` in document order, outside templates."""
    for child in list(getattr(root, "children", None) or []):
        yield child
        yield from _nodes(child)


def _text_children(element: Element) -> Iterator[Text]:
    for child in list(element.children or []):
        if isinstance(child, Text):
            yield child


def _line(node: Any) -> int:
    return int(getattr(node, "origin_line", None) or 1)


def _check_element(element: Element, out: _Collector) -> None:
    name = element.name.lower()
    line = _line(element)
    attrs = {key.lower(): value or "" for key, value in (element.attrs or {}).items()}
    if name in _FORBIDDEN_ELEMENTS:
        out.block(
            "element.forbidden",
            line,
            f"<{name}> is not allowed in a report: it loads, embeds, submits or "
            "redirects.",
        )
    if name == "meta" and "http-equiv" in attrs:
        out.block(
            "element.forbidden",
            line,
            "<meta http-equiv> is not allowed (no refresh, no policy changes).",
        )
    if name == "html" and "manifest" in attrs:
        out.block("reference.external", line, "<html manifest> is not allowed.")
    if name == "link":
        _check_link(attrs, line, out)
    elif name == "script":
        _check_script(element, attrs, line, out)
    elif name == "style":
        css = "".join(text.data or "" for text in _text_children(element))
        _check_stylesheet(css, _first_text_line(element), out)
    elif name in _SVG_ANIMATIONS:
        target = attrs.get("attributename", "").strip().lower()
        if target in _URL_ATTRIBUTE_NAMES:
            out.block(
                "svg.animate",
                line,
                f"<{element.name}> may not animate the {target!r} attribute.",
            )
    else:
        _check_text(element, out)
    for attribute, value in attrs.items():
        _check_attribute(element, name, attribute, value, line, out)


def _first_text_line(element: Element) -> int:
    for text in _text_children(element):
        return _line(text)
    return _line(element)


def _check_link(attrs: dict[str, str], line: int, out: _Collector) -> None:
    rel = set(attrs.get("rel", "").lower().split())
    href = attrs.get("href", "")
    if rel != {"stylesheet"}:
        out.block(
            "link.forbidden",
            line,
            'only <link rel="stylesheet"> to a runtime stylesheet is allowed; '
            f"rel={attrs.get('rel', '')!r} is not.",
        )
        return
    if out.manifest.kind_of(href) != "stylesheet":
        out.block(
            "reference.external",
            line,
            f"stylesheet {href!r} is not a runtime stylesheet; use one listed in "
            "the runtime manifest.",
        )


def _check_script(
    element: Element, attrs: dict[str, str], line: int, out: _Collector
) -> None:
    script_type = attrs.get("type", "").strip().lower()
    if script_type == "module":
        out.block(
            "script.module",
            line,
            'a report script must be classic, not type="module".',
        )
        return
    if "src" in attrs:
        src = attrs["src"]
        if out.manifest.kind_of(src) != "script":
            out.block(
                "script.src",
                line,
                f"<script src={src!r}> is not a runtime script; scripts load only "
                "from the runtime manifest.",
            )
        return
    source = "".join(text.data or "" for text in _text_children(element))
    first_line = _first_text_line(element)
    if script_type in _JSON_SCRIPT_TYPES:
        _check_json(source, first_line, out)
        return
    if script_type not in _CLASSIC_SCRIPT_TYPES:
        out.block(
            "script.type",
            line,
            f'<script type="{script_type}"> is not allowed; use a classic script '
            'or type="application/json" for data.',
        )
        return
    _check_javascript(source, first_line, out)


def _check_json(source: str, line: int, out: _Collector) -> None:
    try:
        data = json.loads(source)
    except ValueError as exc:
        out.warn("json.invalid", line, f"the JSON data block does not parse: {exc}")
        return
    for value in _json_strings(data):
        _check_literal_text(value, line, out)


def _json_strings(data: object) -> Iterator[str]:
    if isinstance(data, str):
        yield data
    elif isinstance(data, dict):
        for key, value in data.items():
            yield str(key)
            yield from _json_strings(value)
    elif isinstance(data, list):
        for item in data:
            yield from _json_strings(item)


def _check_text(element: Element, out: _Collector) -> None:
    for text in _text_children(element):
        _check_literal_text(text.data or "", _line(text), out)


def _check_literal_text(value: str, line: int, out: _Collector) -> None:
    if _URL_SHAPED.search(value):
        out.warn(
            "literal.url",
            line,
            "a URL is written as text; that is fine for a citation, but it can "
            "never be a link or a load.",
        )
    if _AMOUNT.search(value):
        out.warn(
            "amount.unmasked",
            line,
            "a currency amount is written directly; render amounts with mn.usd() "
            "so the privacy toggle can mask them.",
        )


# ---- attributes and references ----------------------------------------------------


def _check_attribute(
    element: Element,
    name: str,
    attribute: str,
    value: str,
    line: int,
    out: _Collector,
) -> None:
    if attribute.startswith("on"):
        # A handler is a function body, so ``return`` is legal; the wrapper adds
        # no line.
        _check_javascript(f"(function (event) {{{value}\n}});", line, out)
        return
    if attribute == "style":
        _check_declarations(value, line, out)
        return
    if attribute in _NEVER_ATTRIBUTES:
        out.block(
            "reference.external",
            line,
            f"the {attribute!r} attribute is not allowed in a report.",
        )
        return
    if attribute in {"href", "xlink:href"}:
        _check_href(element, name, attribute, value, line, out)
        return
    if attribute in _IMAGE_ATTRIBUTES:
        if name == "script":
            return
        _check_reference(value, "image", line, out, attribute=attribute)
        return
    if element.namespace == "svg" and "(" in value:
        _check_css_values(tinycss2.parse_component_value_list(value), line, out)


def _check_href(
    element: Element,
    name: str,
    attribute: str,
    value: str,
    line: int,
    out: _Collector,
) -> None:
    if name == "link" and element.namespace == "html":
        return  # _check_link owns the stylesheet href
    if element.namespace == "svg" and name in _SVG_IMAGE_LOADERS:
        if _strip_url(value).startswith("#"):
            return
        _check_reference(value, "image", line, out, attribute=attribute)
        return
    if element.namespace == "svg" and name == "script":
        out.block(
            "script.src",
            line,
            "an SVG <script> is not allowed; use an HTML <script>.",
        )
        return
    if not _strip_url(value).startswith("#"):
        out.block(
            "link.offpage",
            line,
            f"<{element.name} {attribute}={value!r}> leaves the page; only "
            "#fragment links are allowed. Write a citation as plain text.",
        )


def _strip_url(value: str) -> str:
    """The URL as the URL parser reads it: no tab/newline, no edge controls."""
    return re.sub(r"[\t\n\r]", "", value).strip(
        "\x00\x01\x02\x03\x04\x05\x06\x07\x08"
        "\x0b\x0c\x0e\x0f\x10\x11\x12\x13\x14"
        "\x15\x16\x17\x18\x19\x1a\x1b\x1c\x1d"
        "\x1e\x1f "
    )


def _data_type(url: str) -> str | None:
    """The MIME type of a ``data:`` URL, lower-cased, or ``None``."""
    match = re.match(r"(?i)data:([^,;]*)", url)
    return match.group(1).strip().lower() if match else None


def _check_reference(
    raw: str,
    kind: FileKind,
    line: int,
    out: _Collector,
    *,
    attribute: str,
    fragment_ok: bool = False,
) -> None:
    url = _strip_url(raw)
    if fragment_ok and url.startswith("#"):
        return
    allowed_data = _DATA_FONT_TYPES if kind == "font" else _DATA_IMAGE_TYPES
    data_type = _data_type(url)
    if data_type is not None:
        if data_type in allowed_data:
            return
        out.block(
            "reference.external",
            line,
            f"{attribute}: a data: URL of type {data_type or '(none)'!r} is not "
            f"an allowed {kind}.",
        )
        return
    actual = out.manifest.kind_of(raw)
    if actual == kind:
        return
    if actual is not None:
        out.block(
            "reference.kind",
            line,
            f"{attribute}: {raw!r} is a runtime {actual}, not a {kind}.",
        )
        return
    out.block(
        "reference.external",
        line,
        f"{attribute}: {raw!r} is not allowed; a report loads only runtime "
        f"files and data: {kind}s.",
    )


# ---- CSS ----------------------------------------------------------------------------


def _check_stylesheet(css: str, line: int, out: _Collector) -> None:
    rules = tinycss2.parse_stylesheet(css, skip_comments=True, skip_whitespace=True)
    _check_rules(rules, line, out, font_face=False)


def _check_rules(
    rules: list[Any], base: int, out: _Collector, *, font_face: bool
) -> None:
    for rule in rules:
        line = base + (getattr(rule, "source_line", 1) or 1) - 1
        if rule.type == "error":
            _check_css_error(rule, line, out)
        elif rule.type == "at-rule":
            keyword = rule.lower_at_keyword
            if keyword in {"import", "namespace"}:
                out.block(
                    "css.import",
                    line,
                    f"@{keyword} is not allowed; link a runtime stylesheet instead.",
                )
                continue
            _check_css_values(rule.prelude, base, out)
            if rule.content is None:
                continue
            if keyword == "font-face":
                _check_declaration_tokens(rule.content, base, out, font_face=True)
            else:
                nested = tinycss2.parse_blocks_contents(
                    rule.content, skip_comments=True, skip_whitespace=True
                )
                _check_rules(nested, base, out, font_face=font_face)
        elif rule.type == "qualified-rule":
            _check_css_values(rule.prelude, base, out)
            _check_declaration_tokens(rule.content, base, out, font_face=font_face)
        else:  # a declaration: blocks are skipped of comments and whitespace
            _check_css_values(rule.value, base, out, font_face=font_face)


def _check_declaration_tokens(
    tokens: list[Any], base: int, out: _Collector, *, font_face: bool
) -> None:
    nested = tinycss2.parse_blocks_contents(
        tokens, skip_comments=True, skip_whitespace=True
    )
    _check_rules(nested, base, out, font_face=font_face)


def _check_declarations(value: str, line: int, out: _Collector) -> None:
    nested = tinycss2.parse_blocks_contents(
        value, skip_comments=True, skip_whitespace=True
    )
    for node in nested:
        if node.type == "declaration":
            _check_css_values(node.value, line, out, single_line=True)
        elif node.type == "error":
            _check_css_error(node, line, out)
        else:
            out.block(
                "css.url",
                line,
                "a style attribute may hold declarations only.",
            )


def _check_css_error(node: Any, line: int, out: _Collector) -> None:
    if getattr(node, "kind", "") == "bad-url":
        out.block("css.url", line, "a malformed url() is not allowed.")


def _check_css_values(
    tokens: Iterable[Any] | None,
    base: int,
    out: _Collector,
    *,
    font_face: bool = False,
    single_line: bool = False,
) -> None:
    kind: FileKind = "font" if font_face else "image"
    for token in tokens or ():
        line = (
            base if single_line else base + (getattr(token, "source_line", 1) or 1) - 1
        )
        token_type = token.type
        if token_type == "url":
            _check_reference(
                token.value, kind, line, out, attribute="url()", fragment_ok=True
            )
        elif token_type == "error":
            _check_css_error(token, line, out)
        elif token_type == "function":
            name = token.lower_name
            if name in {"url", "src"}:
                strings = [arg for arg in token.arguments if arg.type == "string"]
                if len(strings) != 1:
                    out.block(
                        "css.url",
                        line,
                        f"{name}() must hold one quoted URL.",
                    )
                    continue
                _check_reference(
                    strings[0].value,
                    kind,
                    line,
                    out,
                    attribute=f"{name}()",
                    fragment_ok=True,
                )
                continue
            if name in {"image-set", "-webkit-image-set", "cross-fade", "image"}:
                for arg in token.arguments:
                    if arg.type == "string":
                        _check_reference(
                            arg.value, "image", line, out, attribute=f"{name}()"
                        )
            _check_css_values(
                token.arguments, base, out, font_face=font_face, single_line=single_line
            )
        elif token_type in {"() block", "[] block", "{} block"}:
            _check_css_values(
                token.content, base, out, font_face=font_face, single_line=single_line
            )


# ---- JavaScript ----------------------------------------------------------------------


def _check_javascript(source: str, base: int, out: _Collector) -> None:
    tree = Parser(_JS).parse(source.encode("utf-8"))
    root = tree.root_node
    if root.has_error:
        bad = next((n for n in _js_nodes(root) if n.is_error or n.is_missing), root)
        out.block(
            "js.parse",
            base + bad.start_point.row,
            "this script does not parse as a classic script; code the review "
            "cannot read is not allowed.",
        )
        return
    for node in _js_nodes(root):
        _check_js_node(node, base, out)


def _js_nodes(root: Node) -> Iterator[Node]:
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


def _text(node: Node) -> str:
    return (node.text or b"").decode("utf-8", "replace")


def _js_string(node: Node) -> str:
    """The value of a string literal node, escapes decoded."""
    raw = _text(node)[1:-1]
    return _decode_js_escapes(raw)


_SIMPLE_ESCAPES: Final = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "b": "\b",
    "f": "\f",
    "v": "\v",
    "0": "\0",
}


def _decode_js_escapes(raw: str) -> str:
    def replace(match: re.Match[str]) -> str:
        body = match.group(1)
        if body.startswith("x"):
            return chr(int(body[1:], 16))
        if body.startswith("u{"):
            return chr(int(body[2:-1], 16))
        if body.startswith("u"):
            return chr(int(body[1:], 16))
        if body in {"\n", "\r\n", "\r", "\u2028", "\u2029"}:
            return ""
        return _SIMPLE_ESCAPES.get(body, body)

    return re.sub(
        r"\\(x[0-9A-Fa-f]{2}|u\{[0-9A-Fa-f]+\}|u[0-9A-Fa-f]{4}|\r\n|[\s\S])",
        replace,
        raw,
    )


_KEY_FIELDS: Final = {
    "pair": "key",
    "method_definition": "name",
    "field_definition": "property",
}


def _is_object_key(node: Node) -> bool:
    """Whether ``node`` names an object key or a class member, not a property read."""
    parent = node.parent
    field_name = _KEY_FIELDS.get(parent.type) if parent is not None else None
    key = parent.child_by_field_name(field_name) if parent and field_name else None
    return key is not None and key.id == node.id


def _check_name(name: str, node: Node, base: int, out: _Collector, *, how: str) -> None:
    line = base + node.start_point.row
    if "\\" in name:
        out.block(
            "js.escaped_identifier",
            line,
            "escaped identifiers are not allowed; write names plainly.",
        )
        return
    entry = _BLOCKED_NAMES.get(name)
    if entry is not None:
        rule, why = entry
        out.block(rule, line, f"{how} {name!r} is not allowed: {why}.")


def _check_js_node(node: Node, base: int, out: _Collector) -> None:
    kind = node.type
    line = base + node.start_point.row
    if kind == "identifier":
        name = _text(node)
        if name in _WINDOW_NAMES:
            parent = node.parent
            is_member_object = (
                parent is not None
                and parent.type in {"member_expression", "subscript_expression"}
                and (parent.child_by_field_name("object") or parent).id == node.id
            )
            if not is_member_object or name in {"top", "parent"}:
                out.block(
                    "js.global_alias",
                    line,
                    f"{name!r} names the window; use window.x for a window property "
                    "and rename any local variable spelled the same.",
                )
                return
        _check_name(name, node, base, out, how="the identifier")
    elif kind in {"property_identifier", "shorthand_property_identifier"}:
        if kind == "property_identifier" and _is_object_key(node):
            return
        _check_name(_text(node), node, base, out, how="the property")
    elif kind == "shorthand_property_identifier_pattern":
        _check_name(_text(node), node, base, out, how="the binding")
    elif kind == "subscript_expression":
        _check_subscript(node, base, out)
    elif kind == "string":
        _check_js_string(_js_string(node), line, out)
    elif kind == "template_string":
        _check_template(node, base, out)
    elif kind == "binary_expression":
        _check_concatenation(node, line, out)
    elif kind in {"call_expression", "new_expression"}:
        _check_call(node, base, out)
    elif kind.startswith("jsx_"):
        out.block("js.parse", line, "JSX is not JavaScript; write plain DOM code.")
    elif kind in {"import", "import_statement", "export_statement"}:
        out.block(
            "js.module",
            line,
            "module syntax and import() are not allowed: a report script is "
            "classic and loads nothing.",
        )
    elif kind == "with_statement":
        out.block("js.dynamic_code", line, "the with statement is not allowed.")
    elif kind == "this":
        _check_this(node, line, out)


def _check_this(node: Node, line: int, out: _Collector) -> None:
    parent = node.parent
    in_subscript = parent is not None and parent.type == "subscript_expression"
    index = parent.child_by_field_name("index") if parent and in_subscript else None
    if index is not None and index.type not in {"string", "number"}:
        out.block(
            "js.computed_global",
            line,
            "this[...] with a computed key is not allowed; at top level "
            "this is the window.",
        )


def _check_subscript(node: Node, base: int, out: _Collector) -> None:
    line = base + node.start_point.row
    target = node.child_by_field_name("object")
    index = node.child_by_field_name("index")
    assert target is not None and index is not None
    if index.type == "string":
        key = _js_string(index)
        if key not in _BLOCKED_STRINGS:  # the string check reports those
            _check_name(key, index, base, out, how="the key")
        return
    if (
        target.type == "identifier"
        and _text(target) in _GLOBAL_OBJECTS
        and index.type != "number"
    ):
        out.block(
            "js.computed_global",
            line,
            f"{_text(target)}[...] with a computed key is not allowed; name "
            "the property directly.",
        )


def _check_js_string(value: str, line: int, out: _Collector) -> None:
    if value in _BLOCKED_STRINGS:
        rule, why = _BLOCKED_NAMES.get(
            value, ("js.url_property", "it names a blocked API")
        )
        out.block(rule, line, f"the string {value!r} names a blocked API: {why}.")
    if _DANGEROUS_SCHEME.search(value):
        out.block(
            "js.url_build",
            line,
            "a javascript: or data:text/html URL is not allowed.",
        )
    if _MARKUP_IN_STRING.search(value):
        out.block(
            "js.markup",
            line,
            "a script string builds markup that loads, links or runs code; write "
            "that markup in the HTML, where it is reviewed.",
        )
    _check_literal_text(value, line, out)


def _check_template(node: Node, base: int, out: _Collector) -> None:
    line = base + node.start_point.row
    static = "".join(
        _decode_js_escapes(_text(child))
        for child in node.children
        if child.type in {"string_fragment", "escape_sequence"}
    )
    if _URL_BUILD.search(static):
        out.block(
            "js.url_build",
            line,
            "a template string builds a URL; a report loads nothing from script.",
        )
    _check_js_string(static, line, out)


def _string_operand(node: Node) -> str | None:
    if node.type == "string":
        return _js_string(node)
    if node.type == "template_string":
        return "".join(
            _decode_js_escapes(_text(child))
            for child in node.children
            if child.type in {"string_fragment", "escape_sequence"}
        )
    return None


def _check_concatenation(node: Node, line: int, out: _Collector) -> None:
    operator = node.child_by_field_name("operator")
    if operator is None or _text(operator) != "+":
        return
    for side in ("left", "right"):
        operand = node.child_by_field_name(side)
        value = _string_operand(operand) if operand is not None else None
        if value is not None and _URL_BUILD.search(value):
            out.block(
                "js.url_build",
                line,
                "string concatenation builds a URL; a report loads nothing from "
                "script.",
            )
            return


def _callee_name(function: Node) -> str | None:
    if function.type == "identifier":
        return _text(function)
    if function.type == "member_expression":
        prop = function.child_by_field_name("property")
        return _text(prop) if prop is not None else None
    return None


def _arguments(node: Node) -> list[Node]:
    args = node.child_by_field_name("arguments")
    if args is None:
        return []
    return [child for child in args.named_children if child.type != "comment"]


def _check_call(node: Node, base: int, out: _Collector) -> None:
    line = base + node.start_point.row
    function = node.child_by_field_name("function") or node.child_by_field_name(
        "constructor"
    )
    assert function is not None
    name = _callee_name(function)
    args = _arguments(node)
    if name in {"setTimeout", "setInterval"} and args:
        if _string_operand(args[0]) is not None or args[0].type == "binary_expression":
            out.block(
                "js.dynamic_code",
                line,
                f"{name}() with a string is eval; pass a function.",
            )
    elif name in {"setAttribute", "setAttributeNS", "removeAttribute"}:
        position = 1 if name == "setAttributeNS" else 0
        target = args[position] if len(args) > position else None
        value = _string_operand(target) if target is not None else None
        if name == "removeAttribute":
            return
        if value is None:
            out.block(
                "js.set_attribute",
                line,
                f"{name}() needs a literal attribute name.",
            )
        elif value.lower() in _URL_ATTRIBUTE_NAMES or value.lower().startswith("on"):
            out.block(
                "js.set_attribute",
                line,
                f"{name}({value!r}, ...) is not allowed: runtime files load by tag "
                "and handlers are written in the HTML.",
            )
    elif name in {"createElement", "createElementNS"}:
        position = 1 if name == "createElementNS" else 0
        target = args[position] if len(args) > position else None
        value = _string_operand(target) if target is not None else None
        if value is None:
            out.block(
                "js.create_element",
                line,
                f"{name}() needs a literal tag name.",
            )
        elif value.lower() in _CREATE_FORBIDDEN:
            out.block(
                "js.create_element",
                line,
                f"{name}({value!r}) is not allowed; write that element in the HTML.",
            )
    elif name in {"NumberFormat", "toLocaleString"} and any(
        _string_operand(arg) == "currency" for arg in _js_descendants(args)
    ):
        out.warn(
            "amount.formatter",
            line,
            "a currency formatter bypasses the privacy toggle; use mn.usd() or "
            "mn.fmt.usd.",
        )


def _js_descendants(nodes: list[Node]) -> Iterator[Node]:
    for node in nodes:
        yield from _js_nodes(node)
