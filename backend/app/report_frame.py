"""Pure report wrapper and browser policy construction (#0369)."""

import json
import re
from collections.abc import Mapping
from html import escape

from app.report_review import head_insertion_offset

_HOST = re.compile(
    r"(?:[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*|\[[0-9A-Fa-f:.]+\])(?::\d{1,5})?"
)


def app_origin(headers: Mapping[str, str], scheme: str) -> str | None:
    """Use a syntactically valid proxy/browser origin, or fail closed."""
    host = (
        (headers.get("x-forwarded-host") or headers.get("host") or "")
        .split(",")[0]
        .strip()
    )
    proto = (headers.get("x-forwarded-proto") or scheme).split(",")[0].strip().lower()
    if proto not in {"http", "https"} or not _HOST.fullmatch(host):
        return None
    return f"{proto}://{host}"


def frame_csp(origin: str | None) -> str:
    """The srcdoc inherits this policy; frame-src blocks navigation before I/O."""
    runtime = f" {origin}/report-runtime/" if origin else ""
    ancestors = origin or "'none'"
    return "; ".join(
        [
            "default-src 'none'",
            f"script-src 'unsafe-inline'{runtime}",
            f"style-src 'unsafe-inline'{runtime}",
            f"img-src data:{runtime}",
            f"font-src data:{runtime}",
            "connect-src 'none'",
            "media-src 'none'",
            "object-src 'none'",
            "frame-src 'none'",
            "worker-src 'none'",
            "manifest-src 'none'",
            "form-action 'none'",
            "base-uri 'none'",
            f"frame-ancestors {ancestors}",
            "sandbox allow-scripts allow-modals",
        ]
    )


def frame_document(content: str, *, channel: str, mask: bool) -> str | None:
    """Embed the report as escaped srcdoc in a trusted, opaque sandbox wrapper."""
    offset = head_insertion_offset(content)
    if offset is None:
        return None
    # Escape '<' even in JSON: neither script tags nor srcdoc may escape their container.
    config = json.dumps({"channel": channel, "mask": mask}).replace("<", "\\u003c")
    injection = (
        f"<script>window.__mnConfig={config}</script>"
        '<link rel="stylesheet" href="/report-runtime/report.css">'
        '<script src="/report-runtime/bridge.js"></script>'
    )
    document = content[:offset] + injection + content[offset:]
    channel_json = json.dumps(channel).replace("<", "\\u003c")
    return (
        "<!doctype html><html><head><title>Report</title>"
        "<style>html,body,iframe{margin:0;width:100%;height:100%;border:0}"
        "@media print{iframe{height:100vh}}</style></head><body>"
        '<iframe id="report-child" title="Report document" sandbox="allow-scripts allow-modals" '
        f'referrerpolicy="no-referrer" srcdoc="{escape(document, quote=True)}"></iframe>'
        '<script>const child=document.getElementById("report-child");'
        f"const channel={channel_json};"
        'let loads=0;child.addEventListener("load",()=>{if(++loads>1)'
        'window.parent.postMessage({source:"mn-bridge",channel,type:"diagnostics",'
        'diagnostics:[{level:"error",kind:"navigation",'
        'message:"The report tried to leave its document."}]},"*");});'
        'window.addEventListener("message",event=>{const m=event.data;'
        "if(!m||m.channel!==channel)return;"
        'if(event.source===child.contentWindow&&m.source==="mn-bridge")'
        'window.parent.postMessage(m,"*");'
        'if(event.source===window.parent&&m.type==="print")'
        'child.contentWindow.postMessage(m,"*");});</script></body></html>'
    )
