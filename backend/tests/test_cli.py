import asyncio

import pytest
from conftest import layout, new_client

from whatsit import cli, session
from whatsit.main import create_app


async def test_reset_auth_returns_to_setup_and_keeps_tokens(activate, idp, data_dir, capsys):
    app, c = await activate(idp)
    cookie = c.cookies[session.COOKIE]
    token = app.state.box.encrypt("homebox-token")
    await app.state.db.execute("UPDATE users SET homebox_token = ?", (token,))
    old_secret = app.state.settings.get().session_secret
    users_before = await app.state.db.fetchall("SELECT id, issuer, subject FROM users")

    assert await asyncio.to_thread(cli.main, ["reset-auth", "--data-dir", str(data_dir)]) == 0
    assert "restart" in capsys.readouterr().out.lower()

    app2 = create_app(**layout(data_dir), static_dir=None)
    async with app2.router.lifespan_context(app2):
        values = app2.state.settings.get()
        assert not values.oidc_active and values.session_secret != old_secret
        assert values.oidc_issuer == idp.issuer  # configuration is kept for the next attempt
        async with new_client(app2, cookies={session.COOKIE: cookie}) as other:
            me = (await other.get("/api/v1/auth/me")).json()
            assert me == {"state": "setup", "user": None}
        rows = await app2.state.db.fetchall("SELECT id, issuer, subject FROM users")
        assert [tuple(r) for r in rows] == [tuple(r) for r in users_before]
        kept = await app2.state.db.fetchone(
            "SELECT homebox_token FROM users WHERE homebox_token IS NOT NULL"
        )
        assert app2.state.box.decrypt(kept["homebox_token"]) == "homebox-token"


def test_reset_auth_fails_without_a_database(tmp_path):
    with pytest.raises(SystemExit) as exc:
        cli.main(["reset-auth", "--data-dir", str(tmp_path)])
    assert "whatsit.db" in str(exc.value)
    assert not (tmp_path / "whatsit.db").exists()


def test_serve_passes_options_to_uvicorn(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **kw: seen.update(app=app, **kw))
    cli.main(["serve", "--data-dir", str(tmp_path), "--port", "9001"])
    assert (seen["host"], seen["port"]) == ("0.0.0.0", 9001)
    assert seen["app"].state.data_dir == tmp_path


def test_serve_takes_photos_and_cache_dirs(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **kw: seen.update(app=app))
    cli.main(
        ["serve", "--data-dir", str(tmp_path / "d"), "--photos-dir", str(tmp_path / "p"),
         "--cache-dir", str(tmp_path / "c")]
    )  # fmt: skip
    state = seen["app"].state
    assert (state.data_dir, state.photos_dir, state.cache_dir) == (
        tmp_path / "d", tmp_path / "p", tmp_path / "c")  # fmt: skip
    args = cli.parse_args(["serve"])
    assert (str(args.photos_dir), str(args.cache_dir)) == ("/photos", "/cache")


def test_defaults_to_data_dir():
    args = cli.parse_args(["serve"])
    assert str(args.data_dir) == "/data" and args.port == 8000 and args.host == "0.0.0.0"
    assert str(cli.parse_args(["reset-auth"]).data_dir) == "/data"


def test_serve_logging_drops_query_strings_and_quiets_httpx(tmp_path, monkeypatch):
    import logging
    import logging.config

    seen = {}
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **kw: seen.update(kw))
    cli.main(["serve", "--data-dir", str(tmp_path)])
    config = seen["log_config"]
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:1", "GET", "/api/v1/auth/callback?code=SECRET&state=S2", "1.1", 302),
        None,
    )
    names = config["handlers"]["access"]["filters"]
    for name in names:
        factory = config["filters"][name]["()"]
        assert factory().filter(record)
    text = record.getMessage()
    assert "/api/v1/auth/callback" in text and "SECRET" not in text and "S2" not in text
    # httpx logs full request URLs at INFO: keep them out
    assert config["loggers"]["httpx"]["level"] == "WARNING"


def test_start_and_reset_auth_print_no_warnings(tmp_path):
    import subprocess
    import sys

    code = "import warnings; warnings.simplefilter('default'); import whatsit.cli, whatsit.main"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stderr == ""
