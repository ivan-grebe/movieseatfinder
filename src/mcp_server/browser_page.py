"""Show a readable page to people who open /mcp in a browser."""

from pathlib import Path

from starlette.datastructures import Headers
from starlette.responses import HTMLResponse, Response

MCP_BROWSER_PAGE = (
    Path(__file__).resolve().parents[1] / "web" / "templates" / "mcp.html"
).read_text(encoding="utf-8")


def _is_browser_navigation(scope):
    if scope["method"] not in {"GET", "HEAD"}:
        return False
    headers = Headers(scope=scope)
    return (
        headers.get("sec-fetch-mode") == "navigate"
        or headers.get("sec-fetch-dest") == "document"
        or "text/html" in headers.get("accept", "")
    )


class BrowserPageMiddleware:
    """Answer browser visits with the MCP info page, refuse other GET/HEADs, and pass on the rest."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if _is_browser_navigation(scope):
            response = HTMLResponse(
                "" if scope["method"] == "HEAD" else MCP_BROWSER_PAGE,
                headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"},
            )
            await response(scope, receive, send)
            return
        if scope["method"] in {"GET", "HEAD"}:
            await Response(status_code=405, headers={"Allow": "POST"})(scope, receive, send)
            return
        await self.app(scope, receive, send)
