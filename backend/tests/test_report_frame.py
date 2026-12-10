"""Pure report isolation policy and srcdoc escaping (#0369)."""

from html.parser import HTMLParser

import pytest

from app.report_frame import app_origin, frame_csp, frame_document


@pytest.mark.parametrize(
    "headers,scheme,expected",
    [
        ({"host": "127.0.0.1:1234"}, "http", "http://127.0.0.1:1234"),
        ({"host": "[::1]:8000"}, "http", "http://[::1]:8000"),
        (
            {
                "host": "backend:8000",
                "x-forwarded-host": "localhost:5173, proxy",
                "x-forwarded-proto": "https, http",
            },
            "http",
            "https://localhost:5173",
        ),
        ({}, "http", None),
        ({"host": "x/escape"}, "http", None),
        ({"host": "localhost"}, "javascript", None),
        ({"host": "localhost;script-src *"}, "http", None),
    ],
)
def test_origin_is_plain_http_authority(headers, scheme, expected):
    assert app_origin(headers, scheme) == expected


def test_policy_is_closed_and_scopes_runtime_to_a_path():
    csp = frame_csp("http://localhost:5173")
    assert "default-src 'none'" in csp
    assert "frame-src 'none'" in csp
    assert "connect-src 'none'" in csp
    assert "script-src 'unsafe-inline' http://localhost:5173/report-runtime/" in csp
    assert "frame-ancestors http://localhost:5173" in csp
    assert "allow-same-origin" not in csp
    assert "allow-top-navigation" not in csp
    assert "allow-popups" not in csp
    assert "/report-runtime/" not in frame_csp(None)
    assert "frame-ancestors 'none'" in frame_csp(None)


class FrameParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.frames = []
        self.scripts = 0

    def handle_starttag(self, tag, attrs):
        if tag == "iframe":
            self.frames.append(dict(attrs))
        if tag == "script":
            self.scripts += 1


def test_untrusted_document_cannot_escape_srcdoc_attribute_or_wrapper_script():
    content = '<!doctype html><html><head></head><body>" & </iframe><script>fetch("/api/accounts")</script></body></html>'
    result = frame_document(
        content, channel='</script><img src="https://example.invalid">', mask=True
    )
    parsed = FrameParser()
    parsed.feed(result)
    assert len(parsed.frames) == 1
    assert parsed.scripts == 1
    child = parsed.frames[0]
    assert child["sandbox"] == "allow-scripts allow-modals"
    assert child["referrerpolicy"] == "no-referrer"
    assert '<script>fetch("/api/accounts")</script>' in child["srcdoc"]
    assert '"mask": true' in child["srcdoc"]
    assert "\\u003c/script>" in child["srcdoc"]
    assert frame_document("<p>no head</p>", channel="", mask=False) is None
