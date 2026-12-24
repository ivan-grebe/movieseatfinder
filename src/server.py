"""Composition root for the website and MCP server."""

from contextlib import asynccontextmanager

from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.middleware import Middleware
from starlette.routing import Mount

from .application import app as website_app
from .mcp_server.server import mcp_protocol_app, mcp_route

SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    (
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data: https://images.fandango.com; connect-src 'self'; "
        "base-uri 'none'; frame-ancestors 'none'; "
        "require-trusted-types-for 'script'; trusted-types 'none'",
    ),
)


class SecurityHeadersMiddleware:
    """Pure-ASGI security headers for both the website and /mcp without streaming overhead."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS:
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)


@asynccontextmanager
async def lifespan(_app):
    async with mcp_protocol_app.router.lifespan_context(mcp_protocol_app):
        yield


app = Starlette(
    routes=[
        mcp_route,
        Mount("/", app=website_app),
    ],
    middleware=[Middleware(SecurityHeadersMiddleware)],
    lifespan=lifespan,
)
