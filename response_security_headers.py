"""Common HTTP response defaults for the app and its local gateways."""

from fastapi import FastAPI
from starlette.types import ASGIApp, Message, Receive, Scope, Send


DEFAULT_HEADERS = (
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
    (b"x-frame-options", b"SAMEORIGIN"),
)


class ResponseSecurityHeaders:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_defaults(message: Message) -> None:
            if message["type"] == "http.response.start":
                # Proxied headers can have mixed case and multiple Set-Cookie fields.
                headers = list(message.get("headers", ()))
                present = {name.lower() for name, _ in headers}
                headers.extend(pair for pair in DEFAULT_HEADERS if pair[0] not in present)
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_defaults)


class SecurityHeadersFastAPI(FastAPI):
    def build_middleware_stack(self) -> ASGIApp:
        # Wrap FastAPI's own server error handler so its 500 responses are covered too.
        return ResponseSecurityHeaders(super().build_middleware_stack())
