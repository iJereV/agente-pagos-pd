"""Per-request headers for the mcp-shop connection.

ADK calls the header provider with a ReadonlyContext before listing and before
calling MCP tools, so every request carries headers built from the current session.

On Agent Runtime the agent runs as its Agent Identity. Its ID tokens are bound to
the runtime's workload certificate (``cnf`` claim), so Cloud Run accepts them only
on mcp-shop's mTLS URL (``*.mtls.run.app``, set by agent/deploy.py) and only over
a connection that presents that certificate. ADK's MCP session manager opens that
connection itself whenever google-auth finds the workload certificate
(GOOGLE_API_CERTIFICATE_CONFIG). The certificate rotates; a token is bound to the
one current when it was fetched. Tokens are therefore never cached here: each
request fetches one, and when a 401 arrives on an mTLS URL after a rotation,
google-auth's session reloads the certificate and retries.
"""

import asyncio
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

import google.auth.transport.requests
from google.adk.agents.readonly_context import ReadonlyContext
from google.oauth2 import id_token

TURN_TOKEN_STATE_KEY = "turn_token"
TURN_TOKEN_HEADER = "X-Turn-Token"
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1"})

IdTokenFetcher = Callable[[str], str]
HeaderProvider = Callable[[ReadonlyContext], Awaitable[dict[str, str]]]


def fetch_google_id_token(audience: str) -> str:
    """Fetches an ID token for the runtime identity; certificate-bound under Agent Identity."""
    return id_token.fetch_id_token(google.auth.transport.requests.Request(), audience)


def audience_for(mcp_url: str) -> str:
    """Cloud Run IAM accepts the service base URL as the ID token audience.

    For the mTLS URL that is the mTLS base URL, which is what a bound token needs.
    """
    parts = urlsplit(mcp_url)
    return f"{parts.scheme}://{parts.netloc}"


def is_loopback(url: str) -> bool:
    """True only for an mcp-shop on this machine (local runs and evals).

    An exact host match: the production URL is a Cloud Run https URL, so anything
    else, including a malformed URL, still gets the IAM token.
    """
    return urlsplit(url).hostname in LOOPBACK_HOSTS


def make_header_provider(
    audience: str, fetch_id_token: IdTokenFetcher = fetch_google_id_token
) -> HeaderProvider:
    """Builds the header provider: Cloud Run IAM bearer token plus the session turn token.

    A loopback mcp-shop has no Cloud Run IAM in front of it, so no ID token is fetched.
    """
    needs_id_token = not is_loopback(audience)

    async def provide(context: ReadonlyContext) -> dict[str, str]:
        headers: dict[str, str] = {}
        if needs_id_token:
            # The fetch is a blocking HTTP call; keep it off the event loop.
            token = await asyncio.to_thread(fetch_id_token, audience)
            headers["Authorization"] = f"Bearer {token}"
        turn_token = context.state.get(TURN_TOKEN_STATE_KEY)
        if turn_token:
            headers[TURN_TOKEN_HEADER] = str(turn_token)
        return headers

    return provide
