"""The report safety review (#0369): a pure gate, so every rule is unit-tested."""

from __future__ import annotations

import pytest

from app.report_review import (
    MAX_REPORT_BYTES,
    Finding,
    Manifest,
    RuntimeFile,
    blocked,
    head_insertion_offset,
    review,
)

MANIFEST = Manifest(
    (
        RuntimeFile("/report-runtime/echarts.min.js", "script", provides="echarts"),
        RuntimeFile("/report-runtime/report.css", "stylesheet"),
        RuntimeFile("/report-runtime/logo.png", "image"),
        RuntimeFile("/report-runtime/inter.woff2", "font"),
    )
)


def page(body: str = "", head: str = "<title>T</title>") -> str:
    return f"<!doctype html>\n<html>\n<head>{head}</head>\n<body>\n{body}\n</body>\n</html>"


def rules(html: str, level: str = "block") -> set[str]:
    return {f.rule for f in review(html, MANIFEST) if f.level == level}


def lines(html: str, rule: str) -> list[int]:
    return [f.line for f in review(html, MANIFEST) if f.rule == rule]


GOOD = """<!doctype html>
<html lang="en">
<head>
<title>Spending 2026</title>
<script src="/report-runtime/echarts.min.js"></script>
<link rel="stylesheet" href="/report-runtime/report.css">
<meta charset="utf-8"><meta name="viewport" content="width=device-width">
<style>
.x { color: red; fill: url(#grad) }
@media print { .y { break-before: page; background: url(/report-runtime/logo.png) } }
@font-face { font-family: I; src: url("/report-runtime/inter.woff2") format("woff2") }
@page { size: letter; @bottom-center { content: counter(page) } }
.z { background-image: url(data:image/png;base64,AAAA) }
@layer base;
</style>
</head>
<body onload="return true">
<h1 id="top">Spending</h1>
<img src="/report-runtime/logo.png" alt="">
<img src="data:image/svg+xml;utf8,%3Csvg%3E">
<div class="mn-kpis"><span data-amount="12.5"></span></div>
<div id="c" class="mn-chart" style="height: 300px; background: url(#g)"></div>
<svg width="10" height="10"><defs><linearGradient id="g"></linearGradient></defs>
<rect fill="url(#g)" transform="translate(1, 2)"/><use href="#g"/>
<image href="#g"/><image href="data:image/png;base64,AA"/></svg>
<script type="application/json" id="d">{"months": ["Jan"], "totals": [12.5]}</script>
<script>
const d = mn.data('d');
const opts = { top: 10, open: true, print: false };
class C { print() { return 1 } }
mn.chart(document.getElementById('c'), {
  grid: { top: 10 },
  xAxis: { type: 'category', data: d.months },
  series: [{ type: 'bar', data: d.totals }],
});
document.querySelectorAll('[data-amount]').forEach(el => {
  el.textContent = mn.usd(Number(el.dataset.amount));
});
window.addEventListener('resize', () => {});
setTimeout(render, 10); setTimeout(() => {}, 10);
const rows = d.totals.map((t, i) => `<tr><td>${d.months[i]}</td></tr>`).join('');
const x = d['months']; const y = window['innerWidth']; const z = d.totals[0];
el.setAttribute('class', 'a'); el.removeAttribute('title');
document.createElement('div'); document.createElementNS('svg', 'g');
const label = 'Jan' + i; const q = 1 - 2; const when = new Date; const w0 = window[0];
function render() { return this.value }
</script>
<a href="#top">Back to top</a>
<template><p>Later</p></template>
</body>
</html>"""


def test_a_well_formed_report_has_no_findings() -> None:
    assert review(GOOD, MANIFEST) == []


def test_blocked_is_true_only_for_a_block_finding() -> None:
    assert not blocked([Finding("warn", "x", 1, "m")])
    assert blocked([Finding("warn", "x", 1, "m"), Finding("block", "y", 2, "m")])
    assert Finding("block", "r", 3, "m").as_dict() == {
        "level": "block",
        "rule": "r",
        "line": 3,
        "message": "m",
    }


# ---- structure ---------------------------------------------------------------


def test_an_oversized_report_is_refused_before_parsing() -> None:
    findings = review("x" * (MAX_REPORT_BYTES + 1), MANIFEST)
    assert [f.rule for f in findings] == ["structure.size"]


def test_structure_requires_doctype_html_head_and_body() -> None:
    assert {
        "structure.doctype",
        "structure.html",
        "structure.head",
        "structure.body",
    } <= rules("<p>hello</p>")
    assert "structure.title" in rules(page(head=""), "warn")


def test_head_must_be_literal_and_first() -> None:
    assert "structure.head" in rules(
        "<!doctype html><html><head lang=en></head><body></body></html>"
    )
    script_first = (
        "<!doctype html><html><script>x()</script><head></head><body></body></html>"
    )
    assert "structure.head_first" in rules(script_first)
    text_first = "<!doctype html><html>hello<head></head><body></body></html>"
    assert "structure.head" in rules(text_first) or "structure.head_first" in rules(
        text_first
    )
    comment_first = "<!doctype html><html><!-- c --><head></head><body></body></html>"
    assert "structure.head_first" not in rules(comment_first)


def test_head_insertion_offset_is_after_the_literal_head_tag() -> None:
    html = page()
    offset = head_insertion_offset(html)
    assert offset is not None
    assert html[:offset].endswith("<head>")
    assert head_insertion_offset("<p>no head</p>") is None
    assert head_insertion_offset("<!doctype html><html><HEAD class=x>") is None


# ---- elements and references -------------------------------------------------


@pytest.mark.parametrize(
    "markup",
    [
        "<iframe></iframe>",
        "<applet></applet>",
        "<object data='x'></object>",
        "<embed src='x'>",
        "<form action='#'></form>",
        "<portal></portal>",
        "<audio></audio>",
        "<video></video>",
        "<base href='#a'>",
    ],
)
def test_forbidden_elements_are_blocked(markup: str) -> None:
    assert "element.forbidden" in rules(page(markup))


def test_meta_refresh_and_html_manifest_are_blocked() -> None:
    assert "element.forbidden" in rules(
        page(head='<title>T</title><meta http-equiv="refresh" content="0;url=x">')
    )
    html = "<!doctype html><html manifest='x'><head></head><body></body></html>"
    assert "reference.external" in rules(html)


@pytest.mark.parametrize(
    "markup",
    [
        '<img src="https://evil.example/x.png">',
        '<img src="//evil.example/x.png">',
        '<img src="/api/chat/sessions">',
        '<img src="/report-runtime/../api/x">',
        '<img src="/report-runtime/logo.png?x=1">',
        '<img src="/REPORT-RUNTIME/logo.png">',
        '<img src="data:text/html,<script>1</script>">',
        '<img src=" jav&#x61;script:alert(1)">',
        '<table background="http://x"></table>',
        '<input type="image" src="http://x">',
        '<img srcset="data:image/png;base64,AA 1x">',
        '<button formaction="x">b</button>',
        '<a href="#x" ping="http://x">p</a>',
        '<div srcdoc="x"></div>',
    ],
)
def test_external_and_disguised_references_are_blocked(markup: str) -> None:
    assert "reference.external" in rules(page(markup))


def test_a_runtime_file_must_be_used_for_its_own_kind() -> None:
    assert "reference.kind" in rules(page('<img src="/report-runtime/echarts.min.js">'))
    assert "script.src" in rules(
        page('<script src="/report-runtime/report.css"></script>')
    )
    assert "reference.external" in rules(
        page(head='<link rel="stylesheet" href="/report-runtime/echarts.min.js">')
    )
    assert "reference.kind" in rules(
        page("<style>@font-face { src: url(/report-runtime/logo.png) }</style>")
    )
    assert "reference.external" in rules(
        page("<style>@font-face { src: url(data:image/png;base64,AA) }</style>")
    )
    assert not rules(
        page("<style>@font-face { src: url(data:font/woff2;base64,AA) }</style>")
    )


@pytest.mark.parametrize(
    "markup",
    [
        '<a href="https://example.com">x</a>',
        '<a href="mailto:a@b">x</a>',
        '<a href="javascript:alert(1)">x</a>',
        '<a href="  java\tscript:x">x</a>',
        '<a href="//example.com">x</a>',
        '<area href="http://x">',
        '<svg><a xlink:href="http://x"><text>x</text></a></svg>',
        '<svg><use href="http://x#a"/></svg>',
        '<math href="http://x"></math>',
    ],
)
def test_off_page_links_are_blocked(markup: str) -> None:
    assert "link.offpage" in rules(page(markup))


def test_links_scripts_and_svg_loaders() -> None:
    assert "link.forbidden" in rules(page(head='<link rel="preload" href="x">'))
    assert "link.forbidden" in rules(
        page(head='<link rel="stylesheet preload" href="/report-runtime/report.css">')
    )
    assert "script.src" in rules(page('<script src="/api/chat/x"></script>'))
    assert "script.module" in rules(page('<script type="module">1</script>'))
    assert "script.type" in rules(page('<script type="importmap">{}</script>'))
    assert "script.type" in rules(page('<script type="speculationrules">{}</script>'))
    assert "script.src" in rules(page('<svg><script href="x"></script></svg>'))
    assert "reference.external" in rules(page('<svg><image href="http://x"/></svg>'))
    assert "svg.animate" in rules(
        page('<svg><animate attributeName="href" to="http://x"/></svg>')
    )
    assert "svg.animate" in rules(page('<svg><set attributeName="xlink:href"/></svg>'))
    assert not rules(page('<svg><animate attributeName="opacity" to="1"/></svg>'))
    assert "reference.external" in rules(
        page('<svg><rect filter="url(http://x)"/></svg>')
    )


def test_nested_templates_are_reviewed() -> None:
    markup = "<template><template><iframe></iframe></template></template>"
    assert "element.forbidden" in rules(page(markup))


def test_comments_hide_nothing_the_browser_would_load() -> None:
    assert not rules(page("<!-- <img src='http://x'> -->"))
    assert "reference.external" in rules(page("<!-- x --!><img src='http://x'>"))


# ---- CSS -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "css",
    [
        "@import url(x.css);",
        "@import 'x.css';",
        "@namespace svg url(http://www.w3.org/2000/svg);",
        "a { background: url(http://x) }",
        "a { background: url('http://x') }",
        "a { background: u\\72l(http://x) }",
        "a { background: \\75 rl('http://x') }",
        "a { background-image: image-set('http://x' 1x) }",
        "a { background-image: -webkit-image-set(url(http://x) 1x) }",
        "@media print { a { background: url(//x) } }",
        "@supports (display: grid) { a { cursor: url(http://x), auto } }",
        "a { b { background: url(http://x) } }",
        "a { background: url(http://x }",
        "a { background: url(a b) }",
        "a { background: url('a' 'b') }",
    ],
)
def test_css_references_and_imports_are_blocked(css: str) -> None:
    found = rules(page(f"<style>{css}</style>"))
    assert found & {"css.import", "reference.external", "css.url"}, found


def test_a_stray_css_rule_is_not_a_finding() -> None:
    assert not rules(page("<style>a</style>"))


def test_style_attributes_are_reviewed() -> None:
    assert "reference.external" in rules(
        page("<div style=\"background:url('http://x')\"></div>")
    )
    assert "reference.external" in rules(
        page('<div style="background:url(http://x"></div>')
    )
    assert "css.url" in rules(page('<div style="background:url(a b)"></div>'))
    assert "css.url" in rules(page('<div style="a { b: c }"></div>'))
    assert not rules(page('<div style="color: red; ; bogus"></div>'))


def test_css_line_numbers_follow_the_document() -> None:
    html = page("<style>\n.a {}\n.b { background: url(http://x) }\n</style>")
    assert lines(html, "reference.external") == [7]


# ---- JavaScript ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("script", "rule"),
    [
        ("fetch('x')", "js.network"),
        ("window.fetch('x')", "js.network"),
        ("new XMLHttpRequest()", "js.network"),
        ("new WebSocket('wss://x')", "js.network"),
        ("new EventSource('x')", "js.network"),
        ("navigator.sendBeacon('x')", "js.network"),
        ("new Worker('x')", "js.network"),
        ("navigator.serviceWorker.register('x')", "js.network"),
        ("new RTCPeerConnection()", "js.network"),
        ("new Image()", "js.network"),
        ("const {fetch} = obj", "js.network"),
        ("const o = {fetch}", "js.network"),
        ("importScripts('x')", "js.network"),
        ("el.src = 'x'", "js.url_property"),
        ("el.href = 'x'", "js.url_property"),
        ("el['srcdoc'] = 'x'", "js.url_property"),
        ("location = 'x'", "js.escape"),
        ("location.assign('x')", "js.escape"),
        ("document.location.replace('x')", "js.escape"),
        ("window.open('x')", "js.escape"),
        ("open('x')", "js.escape"),
        ("document.write('x')", "js.escape"),
        ("window.opener.x()", "js.escape"),
        ("parent.postMessage(1, '*')", "js.escape"),
        ("x.contentWindow.y()", "js.escape"),
        ("document.cookie", "js.storage"),
        ("localStorage.setItem('a', 1)", "js.storage"),
        ("indexedDB.open('x')", "js.storage"),
        ("print()", "js.dialog"),
        ("window.print()", "js.dialog"),
        ("alert(1)", "js.dialog"),
        ("eval('1')", "js.dynamic_code"),
        ("new Function('return 1')", "js.dynamic_code"),
        ("({}).constructor.constructor('x')()", "js.dynamic_code"),
        ("setTimeout('x()', 1)", "js.dynamic_code"),
        ("setInterval(`x()`, 1)", "js.dynamic_code"),
        ("setTimeout('a' + b, 1)", "js.dynamic_code"),
        ("Reflect.get(o, k)", "js.dynamic_code"),
        ("with (o) { x }", "js.dynamic_code"),
        ("window[k]", "js.computed_global"),
        ("document[k + 'ie']", "js.computed_global"),
        ("this[k]", "js.computed_global"),
        ("const w = window", "js.global_alias"),
        ("f(globalThis)", "js.global_alias"),
        ("top.x", "js.global_alias"),
        ("const parent = el.parentNode", "js.global_alias"),
        ("f\\u0065tch(1)", "js.escaped_identifier"),
        ("import('x')", "js.module"),
        ("import x from 'y'", "js.module"),
        ("export const a = 1", "js.module"),
        ("const u = 'https://' + host", "js.url_build"),
        ("const u = host + '//x.y'", "js.url_build"),
        ("const u = `https://${host}/x`", "js.url_build"),
        ("const u = `/api/${x}`", "js.url_build"),
        ("const u = 'javascript:alert(1)'", "js.url_build"),
        ("el.innerHTML = '<img src=x onerror=y()>'", "js.markup"),
        ("el.innerHTML = `<iframe></iframe>`", "js.markup"),
        ("el.style.background = 'url(http://x)'", "js.markup"),
        ("el.setAttribute('src', 'x')", "js.set_attribute"),
        ("el.setAttribute('onclick', 'x')", "js.set_attribute"),
        ("el.setAttribute(name, 'x')", "js.set_attribute"),
        ("el.setAttributeNS(null, 'href', 'x')", "js.set_attribute"),
        ("document.createElement('script')", "js.create_element"),
        ("document.createElement('img')", "js.create_element"),
        ("document.createElement(tag)", "js.create_element"),
        ("document.createElementNS(ns, 'iframe')", "js.create_element"),
        ("const x = 'fe\\x74ch'", "js.network"),
        ("const x = <div>a</div>", "js.parse"),
        ("if (", "js.parse"),
        ("a ===", "js.parse"),
    ],
)
def test_script_network_escape_and_dynamic_code_are_blocked(
    script: str, rule: str
) -> None:
    found = rules(page(f"<script>{script}</script>"))
    assert rule in found, found


def test_event_handler_attributes_are_reviewed_as_function_bodies() -> None:
    assert "js.network" in rules(page('<div onclick="fetch(1)"></div>'))
    assert not rules(page('<div onclick="return false"></div>'))


def test_script_line_numbers_follow_the_document() -> None:
    html = page("<script>\nconst a = 1;\nfetch('x');\n</script>")
    assert lines(html, "js.network") == [7]
    assert lines(page("<script>\n\nif (</script>"), "js.parse") == [7]


def test_escape_decoding_covers_every_form() -> None:
    for literal in ("'\\u0066etch'", "'\\u{66}etch'", "'fe\\\ntch'", "'\\tx'"):
        found = rules(page(f"<script>const s = {literal};</script>"))
        if literal != "'\\tx'":
            assert "js.network" in found, literal
        else:
            assert not found


def test_a_script_with_a_src_ignores_its_body() -> None:
    markup = '<script src="/report-runtime/echarts.min.js">fetch(1)</script>'
    assert not rules(page(markup))


# ---- warnings ---------------------------------------------------------------------


def test_urls_and_amounts_in_text_are_warnings() -> None:
    warned = rules(page("<p>See https://example.com for $1,234.50</p>"), "warn")
    assert {"literal.url", "amount.unmasked"} <= warned
    assert "literal.url" in rules(
        page("<script>const s = 'https://x';</script>"), "warn"
    )
    assert "amount.unmasked" in rules(page("<script>const s = '$12';</script>"), "warn")
    assert not rules(page("<p>Amount: <span class=mn-num></span></p>"), "warn")


def test_currency_formatters_are_warned() -> None:
    script = "new Intl.NumberFormat('en-US', {style: 'currency'}).format(1)"
    assert "amount.formatter" in rules(page(f"<script>{script}</script>"), "warn")
    script = "x.toLocaleString('en-US', {style: 'currency', currency: 'USD'})"
    assert "amount.formatter" in rules(page(f"<script>{script}</script>"), "warn")
    assert not rules(page("<script>new Intl.NumberFormat('en-US')</script>"), "warn")


def test_json_blocks_are_parsed_and_scanned() -> None:
    data = '{"src": ["https://x", {"a": "$5"}], "n": 1}'
    warned = rules(page(f'<script type="application/json">{data}</script>'), "warn")
    assert {"literal.url", "amount.unmasked"} <= warned
    assert "json.invalid" in rules(
        page('<script type="application/json">{bad</script>'), "warn"
    )


def test_a_finding_is_reported_once_per_line() -> None:
    html = page("<script>fetch(1); fetch(2);</script>")
    assert len([f for f in review(html, MANIFEST) if f.rule == "js.network"]) == 1


# ---- manifest -----------------------------------------------------------------------


def test_manifest_from_json_keeps_only_valid_runtime_entries() -> None:
    manifest = Manifest.from_json(
        {
            "files": [
                {
                    "path": "/report-runtime/echarts.min.js",
                    "kind": "script",
                    "library": "echarts",
                    "version": "6.1.0",
                    "provides": "echarts",
                    "sha256": "ab",
                    "description": "charts",
                },
                {"path": "/api/x", "kind": "script"},
                {"path": "/report-runtime/../x.js", "kind": "script"},
                {"path": "/report-runtime/", "kind": "script"},
                {"path": "/report-runtime/a.js", "kind": "module"},
                "junk",
            ]
        }
    )
    assert [f.path for f in manifest.files] == ["/report-runtime/echarts.min.js"]
    assert manifest.files[0].provides == "echarts"
    assert manifest.kind_of("/report-runtime/echarts.min.js") == "script"
    assert manifest.kind_of("/report-runtime/other.js") is None
    assert Manifest.from_json([]) == Manifest()
    assert Manifest.from_json({"files": "x"}) == Manifest()
