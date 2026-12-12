import httpx
import pytest

from whatsit.main import create_app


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


@pytest.fixture
async def make_client(data_dir):
    """Build an app with its lifespan running; raise_app_exceptions=False so 500s are observable."""
    stack = []

    async def make(static_dir=None, routers=()):
        app = create_app(data_dir=data_dir, static_dir=static_dir, extra_routers=routers)
        ctx = app.router.lifespan_context(app)
        await ctx.__aenter__()
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        client = httpx.AsyncClient(transport=transport, base_url="http://test")
        stack.append((ctx, client))
        return app, client

    yield make
    for ctx, client in reversed(stack):
        await client.aclose()
        await ctx.__aexit__(None, None, None)
