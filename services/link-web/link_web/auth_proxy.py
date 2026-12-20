"""Transparent reverse proxy for Firebase's sign-in helpers under `/__/auth/`.

The sign-in page uses link-web's own host as `authDomain`, so the helper pages
(`/__/auth/handler`, `/__/auth/iframe`, ...) are same-origin with it. Browsers that
partition third-party storage (Safari's ITP, Chrome's storage partitioning) otherwise
lose the helper's state and show "missing initial state". This is option 3 of
https://firebase.google.com/docs/auth/web/redirect-best-practices: forward GET and
POST to `https://<project>.firebaseapp.com/__/auth/`, never answer with a redirect
of our own.
"""

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import Response

PREFIX = "/__/auth/"

# Hop-by-hop headers (RFC 9110 7.6.1) plus those the proxy recomputes.
_DROP_REQUEST = {
    "host",
    "connection",
    "keep-alive",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "content-length",
    # httpx negotiates and decodes its own encodings; forwarding the browser's
    # (for example br) could return a body httpx cannot decode.
    "accept-encoding",
    # Cloud Run's front end adds these; upstream has no use for them.
    "forwarded",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-cloud-trace-context",
    "traceparent",
}
_DROP_RESPONSE = {
    "connection",
    "keep-alive",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    # The body is returned decoded, so its encoding and length change.
    "content-encoding",
    "content-length",
}


class AuthHelperProxy:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    @classmethod
    def for_project(cls, project_id: str, timeout_seconds: float = 10.0) -> "AuthHelperProxy":
        return cls(
            httpx.AsyncClient(
                base_url=f"https://{project_id}.firebaseapp.com",
                timeout=timeout_seconds,
                follow_redirects=False,
            )
        )

    async def forward(self, request: Request, path: str) -> Response:
        upstream = await self._client.request(
            request.method,
            PREFIX + path,
            params=request.url.query,
            headers=[
                (name, value)
                for name, value in request.headers.items()
                if name.lower() not in _DROP_REQUEST
            ],
            content=await request.body(),
        )
        response = Response(content=upstream.content, status_code=upstream.status_code)
        # Raw header pairs keep repeated headers such as Set-Cookie intact.
        for name, value in upstream.headers.multi_items():
            if name.lower() not in _DROP_RESPONSE:
                response.headers.append(name, value)
        return response

    async def aclose(self) -> None:
        await self._client.aclose()


def mount_auth_proxy(app: FastAPI, proxy: AuthHelperProxy) -> None:
    # The client lives as long as the process; Cloud Run reclaims it with the instance.
    @app.api_route(PREFIX + "{path:path}", methods=["GET", "POST"], include_in_schema=False)
    async def auth_helper(path: str, request: Request) -> Response:
        # Only Firebase's helpers: a dot segment could climb out of /__/auth/ upstream.
        if any(segment in (".", "..") for segment in path.split("/")):
            return Response(status_code=404)
        return await proxy.forward(request, path)
