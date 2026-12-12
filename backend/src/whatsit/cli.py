import argparse
import asyncio
import copy
import logging
import secrets
from pathlib import Path

import uvicorn

from whatsit.db import Database
from whatsit.main import create_app, encrypted_samples
from whatsit.secretbox import SecretBox
from whatsit.settings import SettingsStore

DEFAULT_DATA_DIR = Path("/data")


async def reset_auth(data_dir: Path) -> None:
    """Back to setup mode: users and tokens stay; every existing session stops working."""
    path = data_dir / "whatsit.db"
    if not path.is_file():
        raise SystemExit(f"No database at {path}. Check --data-dir.")
    db = await Database.open(path)
    try:
        samples = await encrypted_samples(db)
        box = SecretBox.open(data_dir, has_secrets=bool(samples))
        for token in samples:
            box.verify(token)
        store = await SettingsStore.load(db, box)
        await store.update_internal(
            {"oidc_active": None, "session_secret": secrets.token_urlsafe(48)}
        )
    finally:
        await db.close()


class StripQuery(logging.Filter):
    """Access-log paths without the query string: callbacks carry a one-time code and state."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and len(record.args) == 5:
            client, method, path, version, status = record.args
            record.args = (client, method, str(path).split("?", 1)[0], version, status)
        return True


def log_config() -> dict:
    config = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    config["filters"] = {"strip_query": {"()": StripQuery}}
    config["handlers"]["access"]["filters"] = ["strip_query"]
    # Their request lines include full URLs, query strings too.
    config["loggers"].update(
        {name: {"level": "WARNING"} for name in ("httpx", "httpcore", "authlib")}
    )
    return config


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="whatsit")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the web app")
    serve.add_argument("--host", default="0.0.0.0")  # noqa: S104 - runs in a container
    serve.add_argument("--port", type=int, default=8000)
    reset = sub.add_parser("reset-auth", help="return to setup mode if sign-in is locked")
    for p in (serve, reset):
        p.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command == "reset-auth":
        asyncio.run(reset_auth(args.data_dir))
        print("Sign-in reset to setup mode. Restart the app for this to take effect.")
        return 0
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    uvicorn.run(
        create_app(data_dir=args.data_dir), host=args.host, port=args.port, log_config=log_config()
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
