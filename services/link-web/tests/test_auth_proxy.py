"""The /__/auth/ proxy forwards Firebase's helpers transparently."""

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from link_web.auth_proxy import AuthHelperProxy, mount_auth_proxy

UPSTREAM = "https://demo.firebaseapp.com"


@pytest.fixture
def seen() -> list[httpx.Request]:
    return []


@pytest.fixture
def client(seen: list[httpx.Request]) -> TestClient:
    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/__/auth/redirect":
            return httpx.Response(302, headers={"location": "https://accounts.google.com/o"})
        return httpx.Response(
            200,
            content=b"<html>handler</html>",
            headers=[
                ("content-type", "text/html; charset=utf-8"),
                ("cache-control", "max-age=1800"),
                ("set-cookie", "a=1; Path=/"),
                ("set-cookie", "b=2; Path=/"),
                ("connection", "keep-alive"),
            ],
        )

    proxy = AuthHelperProxy(
        httpx.AsyncClient(
            base_url=UPSTREAM, transport=httpx.MockTransport(upstream), follow_redirects=False
        )
    )
    app = FastAPI()
    mount_auth_proxy(app, proxy)
    return TestClient(app, base_url="https://link-web.example")


def test_get_is_forwarded_with_path_and_query(client, seen):
    response = client.get("/__/auth/handler", params={"apiKey": "k", "mode": "signIn"})

    assert response.status_code == 200
    assert response.text == "<html>handler</html>"
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert response.headers["cache-control"] == "max-age=1800"
    [request] = seen
    assert str(request.url) == f"{UPSTREAM}/__/auth/handler?apiKey=k&mode=signIn"
    # The upstream sees its own host, not link-web's.
    assert request.headers["host"] == "demo.firebaseapp.com"


def test_post_body_and_headers_are_forwarded(client, seen):
    client.post(
        "/__/auth/handler",
        content=b"state=xyz",
        headers={"content-type": "application/x-www-form-urlencoded", "cookie": "c=3"},
    )

    [request] = seen
    assert request.method == "POST"
    assert request.content == b"state=xyz"
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    assert request.headers["cookie"] == "c=3"


def test_every_set_cookie_reaches_the_browser_and_hop_headers_do_not(client):
    response = client.get("/__/auth/iframe")

    assert response.headers.get_list("set-cookie") == ["a=1; Path=/", "b=2; Path=/"]
    assert "keep-alive" not in response.headers.get("connection", "")


def test_upstream_redirects_are_passed_through_not_followed(client, seen):
    response = client.get("/__/auth/redirect", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == "https://accounts.google.com/o"
    assert len(seen) == 1


@pytest.mark.parametrize("path", ["/__/auth/../secret", "/__/auth/a/%2e%2e/b"])
def test_dot_segments_never_reach_upstream(client, seen, path):
    response = client.get(path)

    assert response.status_code == 404
    assert seen == []


def test_only_get_and_post_are_proxied(client, seen):
    assert client.delete("/__/auth/handler").status_code == 405
    assert seen == []
