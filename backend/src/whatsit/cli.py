import argparse
import asyncio
import copy
import logging
import secrets
from pathlib import Path

import uvicorn

from whatsit import logs, photo_check
from whatsit.db import Database
from whatsit.main import create_app, encrypted_samples
from whatsit.secretbox import SecretBox
from whatsit.settings import SettingsStore

DEFAULT_DATA_DIR = Path("/data")
DEFAULT_PHOTOS_DIR = "auto"  # /photos when mounted, else under the data folder
DEFAULT_CACHE_DIR = "auto"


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


# A stalled upload must not keep the server from stopping: open requests get this long.
GRACEFUL_SHUTDOWN_S = 5


def log_config() -> dict:
    config = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    config["filters"] = {"strip_query": {"()": logs.StripQuery}}
    config["handlers"]["access"]["filters"] = ["strip_query"]
    config["loggers"].update({name: {"level": "WARNING"} for name in logs.QUIET_LOGGERS})
    return config


def _folder(text: str) -> Path | str:
    return text if text == "auto" else Path(text)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="whatsit")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the web app")
    serve.add_argument("--host", default="0.0.0.0")  # noqa: S104 - runs in a container
    serve.add_argument("--port", type=int, default=8000)
    reset = sub.add_parser("reset-auth", help="return to setup mode if sign-in is locked")
    check = sub.add_parser("photo-check", help="score the AI services on your own photos")
    check.add_argument("--photos", type=Path, required=True)
    check.add_argument("--out", type=Path, required=True)
    check.add_argument(
        "--model",
        action="append",
        default=[],
        help="service=model, e.g. anthropic=claude-haiku-5-5",
    )
    check.add_argument("--yes", action="store_true", help="do not ask before spending")
    for p in (serve, reset, check):
        p.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    serve.add_argument("--photos-dir", type=_folder, default=DEFAULT_PHOTOS_DIR)
    serve.add_argument("--cache-dir", type=_folder, default=DEFAULT_CACHE_DIR)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command == "reset-auth":
        asyncio.run(reset_auth(args.data_dir))
        print("Sign-in reset to setup mode. Restart the app for this to take effect.")
        return 0
    if args.command == "photo-check":
        return asyncio.run(
            photo_check.run(
                photos=args.photos,
                out=args.out,
                data_dir=args.data_dir,
                models=args.model,
                yes=args.yes,
            )  # fmt: skip
        )
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    uvicorn.run(
        create_app(data_dir=args.data_dir, photos_dir=args.photos_dir, cache_dir=args.cache_dir),
        host=args.host,
        port=args.port,
        log_config=log_config(),
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
