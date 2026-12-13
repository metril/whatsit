import time
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx
from fake_homebox import HB, FakeHomebox
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey

from whatsit import session
from whatsit.main import create_app
from whatsit.schemas import User
from whatsit.users import LOCAL_ISSUER, upsert_user

PUBLIC_URL = "https://whatsit.example.com"


def layout(data_dir):
    """The three folders beside each other: database, originals, pictures."""
    return {
        "data_dir": data_dir,
        "photos_dir": data_dir.parent / "photos",
        "cache_dir": data_dir.parent / "cache",
    }


@pytest.fixture
def data_dir(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    return d


@pytest.fixture
def static_dir(tmp_path):
    d = tmp_path / "static"
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_text("<html>spa</html>")
    (d / "assets" / "app.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("outside")
    return d


def new_client(app, **kwargs) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    client = httpx.AsyncClient(transport=transport, base_url="https://test", **kwargs)
    client.app = app  # login_as and the OIDC helpers need the app behind the client
    return client


def session_cookie(app, user_id: int) -> str:
    return session.sign(app.state.settings.get().session_secret, session.payload(user_id))


async def login_as(client, *, admin: bool) -> User:
    """Sign the client in as a user of the issuer that is valid right now."""
    app = client.app
    values = app.state.settings.get()
    issuer = values.oidc_issuer if values.oidc_active else LOCAL_ISSUER
    subject = "test-admin" if admin else "test-user"
    user = await upsert_user(app.state.db, issuer, subject, subject, None, admin)
    client.cookies.set(session.COOKIE, session_cookie(app, user.id))
    return user


async def set_oidc_active(app) -> None:
    """Mark sign-in as set up without a test login, for tests about something else."""
    await app.state.settings.update_internal(
        {
            "public_url": PUBLIC_URL,
            "oidc_issuer": "https://idp.example.com",
            "oidc_client_id": "client-abc",
            "oidc_client_secret": "client-secret-xyz",
            "oidc_admin_group": "admins",
            "oidc_active": True,
            "session_secret": "x" * 48,
        }
    )


@pytest.fixture
async def make_client(data_dir):
    """Build an app with its lifespan running; raise_app_exceptions=False so 500s are observable."""
    stack = []

    async def make(static_dir=None, routers=(), print_mover_s=None):
        app = create_app(
            **layout(data_dir),
            static_dir=static_dir,
            extra_routers=routers,
            print_mover_s=print_mover_s,
        )
        ctx = app.router.lifespan_context(app)
        await ctx.__aenter__()
        client = new_client(app)
        stack.append((ctx, client))
        return app, client

    yield make
    for ctx, client in reversed(stack):
        await client.aclose()
        await ctx.__aexit__(None, None, None)


_RSA_KEY = RSAKey.generate_key(2048, parameters={"kid": "k1"}, private=True)
_OTHER_KEY = RSAKey.generate_key(2048, parameters={"kid": "k1"}, private=True)


@dataclass
class Idp:
    """A fake provider: discovery, JWKS, token and userinfo endpoints, with a real RSA key."""

    issuer: str
    mock: respx.MockRouter
    client_id: str = "client-abc"
    client_secret: str = "client-secret-xyz"

    def __post_init__(self):
        base = self.issuer.rstrip("/")
        self.base = base
        self.doc = {
            "issuer": self.issuer,
            "authorization_endpoint": f"{base}/authorize",
            "token_endpoint": f"{base}/token",
            "jwks_uri": f"{base}/jwks",
            "userinfo_endpoint": f"{base}/userinfo",
            "id_token_signing_alg_values_supported": ["RS256"],
        }
        # Tests edit self.doc to model odd providers; the body is rendered per request.
        self.discovery = self.mock.get(f"{base}/.well-known/openid-configuration").mock(
            side_effect=lambda request: httpx.Response(200, json=self.doc)
        )
        keys = KeySet([_RSA_KEY]).as_dict(private=False)
        self.mock.get(f"{base}/jwks").mock(return_value=httpx.Response(200, json=keys))
        self.token_route = self.mock.post(f"{base}/token")
        self.userinfo_route = self.mock.get(f"{base}/userinfo").mock(
            return_value=httpx.Response(200, json={"sub": "user-1"})
        )

    def id_token(self, nonce, *, sub="user-1", groups=("admins",), signing_key=None, **claims):
        now = int(time.time())
        body = {
            "iss": self.issuer,
            "aud": self.client_id,
            "sub": sub,
            "iat": now,
            "exp": now + 300,
            "nonce": nonce,
            "name": "Test User",
            "email": "test@example.com",
            **claims,
        }
        if groups is not None:
            body["groups"] = list(groups)
        return jwt.encode({"alg": "RS256", "kid": "k1"}, body, signing_key or _RSA_KEY)

    def forged_token(self, alg: str, nonce: str) -> str:
        """An ID token with the right claims but a signature a verifier must not accept."""
        import base64
        import hashlib
        import hmac
        import json

        def b64(raw: bytes) -> bytes:
            return base64.urlsafe_b64encode(raw).rstrip(b"=")

        now = int(time.time())
        claims = {"iss": self.issuer, "aud": self.client_id, "sub": "evil", "iat": now,
                  "exp": now + 300, "nonce": nonce, "groups": ["admins"]}  # fmt: skip
        head = b64(json.dumps({"alg": alg, "kid": "k1"}).encode())
        signing_input = head + b"." + b64(json.dumps(claims).encode())
        if alg == "none":
            return (signing_input + b".").decode()
        key = _RSA_KEY.as_pem(private=False)  # the classic confusion: public key as HMAC secret
        return (
            signing_input + b"." + b64(hmac.new(key, signing_input, hashlib.sha256).digest())
        ).decode()

    async def complete(self, client, authorize_url, *, code="code-1", **token_args):
        """Play the provider's side: answer the code exchange, then hit the callback."""
        query = parse_qs(urlsplit(authorize_url).query)
        token = token_args.pop("raw_token", None)
        if token is None:
            token = {
                "access_token": "at-1",
                "token_type": "Bearer",
                "expires_in": 3600,
                "id_token": self.id_token(token_args.pop("nonce", query["nonce"][0]), **token_args),
            }
        self.token_route.mock(return_value=httpx.Response(200, json=token))
        return await client.get(
            "/api/v1/auth/callback", params={"code": code, "state": query["state"][0]}
        )

    async def login(self, client, *, next=None, headers=None, **token_args):
        params = {"next": next} if next is not None else {}
        r = await client.get("/api/v1/auth/login", params=params, headers=headers)
        assert r.status_code == 302, r.text
        return await self.complete(client, r.headers["location"], **token_args)

    async def start_test(self, client, *, admin_group="admins", **overrides):
        body = {
            "issuer": self.issuer,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "admin_group": admin_group,
            **overrides,
        }
        return await client.post("/api/v1/auth/oidc-test", json=body)

    async def run_test_login(self, client, **token_args):
        r = await self.start_test(client)
        assert r.status_code == 200, r.text
        return await self.complete(client, r.json()["authorize_url"], **token_args)


@pytest.fixture
def idp_mock():
    with respx.mock(assert_all_called=False) as mock:
        yield mock


@pytest.fixture
def make_idp(idp_mock):
    return lambda issuer="https://idp.example.com": Idp(issuer, idp_mock)


@pytest.fixture
def idp(make_idp):
    return make_idp()


@pytest.fixture
async def activate(make_client):
    """Run setup sign-in plus a successful OIDC test login; returns (app, client signed in)."""

    async def run(idp, **token_args):
        app, client = await make_client()
        await app.state.settings.update({"public_url": PUBLIC_URL})
        r = await client.post("/api/v1/auth/setup", json={"code": app.state.setup.code})
        assert r.status_code == 200, r.text
        r = await idp.run_test_login(client, **token_args)
        assert r.headers["location"] == "/settings?oidc_test=ok", r.headers["location"]
        return app, client

    return run


@dataclass
class Hb:
    """An app with Homebox set up, a fake Homebox, and one person connected to it."""

    app: object
    client: httpx.AsyncClient
    user: User
    fake: FakeHomebox
    key: str
    collection: str


@pytest.fixture
async def hb(make_client):
    app, client = await make_client()
    await app.state.settings.update({"homebox_url": HB})
    await set_oidc_active(app)
    user = await login_as(client, admin=False)
    with respx.mock(assert_all_called=False) as mock:
        fake = FakeHomebox(mock)
        key = "alex-key-0001"
        cid = fake.collection(key, "Home")
        r = await client.put("/api/v1/me/connections/homebox", json={"token": key})
        assert r.json()["ok"] is True, r.text
        fake.calls.clear()
        yield Hb(app, client, user, fake, key, cid)


async def connect_other(hb: Hb, key: str, *collections: str):
    """A second person, signed in on their own client and connected with their own key."""
    client = new_client(hb.app)
    user = await login_as(client, admin=True)
    hb.fake.keys.setdefault(key, [])
    for name in collections:
        hb.fake.collection(key, name)
    r = await client.put("/api/v1/me/connections/homebox", json={"token": key})
    assert r.json()["ok"] is True, r.text
    return client, user


async def age_memberships(app, seconds: float, user_id: int | None = None) -> None:
    """Make saved confirmations look `seconds` old."""
    from datetime import UTC, datetime, timedelta

    then = (datetime.now(UTC) - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if user_id is None:
        await app.state.db.execute("UPDATE memberships SET checked_at = ?", (then,))
    else:
        await app.state.db.execute(
            "UPDATE memberships SET checked_at = ? WHERE user_id = ?", (then, user_id)
        )


@pytest.fixture
async def serve():
    """A real local HTTP server on a free port: serve(handler) -> base URL.

    handler(writer, path) writes the whole response itself, so tests can dribble bytes.
    """
    import asyncio

    servers = []

    async def start(handler):
        async def on_client(reader, writer):
            try:
                head = await reader.readuntil(b"\r\n\r\n")
                path = head.split(b" ", 2)[1].decode()
                await handler(writer, path)
            except (ConnectionError, asyncio.IncompleteReadError):
                pass
            finally:
                writer.close()

        server = await asyncio.start_server(on_client, "127.0.0.1", 0)
        servers.append(server)
        return f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"

    yield start
    for server in servers:
        server.close()


def pytest_addoption(parser):
    parser.addoption(
        "--full-memory",
        action="store_true",
        help="also run the slow memory tests that decode pictures of the largest allowed size",
    )
    parser.addoption(
        "--shard", metavar="I/N", help="run only slice I of N (1-based); every test is in one slice"
    )


def pytest_collection_modifyitems(config, items):
    """Deterministic split for CI: sort by test id and deal them out round-robin."""
    spec = config.getoption("--shard")
    if not spec:
        return
    index, total = (int(part) for part in spec.split("/"))
    if not 1 <= index <= total:
        raise pytest.UsageError(f"--shard {spec}: I must be between 1 and N")
    ordered = sorted(items, key=lambda item: item.nodeid)
    mine = {item.nodeid for position, item in enumerate(ordered) if position % total == index - 1}
    skipped = [item for item in items if item.nodeid not in mine]
    config.hook.pytest_deselected(items=skipped)
    items[:] = [item for item in items if item.nodeid in mine]


@pytest.fixture(autouse=True)
def forget_what_providers_learned():
    from whatsit.ai.providers import forget

    forget()
    yield
    forget()
