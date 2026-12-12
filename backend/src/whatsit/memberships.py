"""Who may use which Homebox collection. Every feature that shows or changes a collection asks here.

Homebox is the authority: it lists the collections a person's own key can reach. The answer is
kept per person, so nobody ever sees or reaches a collection that Homebox did not list for them.
"""

import asyncio
import time
from datetime import UTC, datetime
from uuid import UUID

from whatsit.db import Database, utcnow
from whatsit.errors import ApiError
from whatsit.homebox_client import (
    HomeboxClient,
    HomeboxError,
    HomeboxForbidden,
    HomeboxNotFound,
    HomeboxRejected,
    HomeboxUnauthorized,
    HomeboxUnavailable,
)
from whatsit.schemas import Collection, User
from whatsit.secretbox import SecretBox
from whatsit.settings import SettingsStore, same_server

FRESH_S = 600  # a confirmation this recent is trusted
STALE_S = 43_200  # the length of a sign-in: when Homebox cannot be asked, this old still counts
RECHECK_S = 30  # a collection that is not listed, or the list itself, is looked at again after this
BACKOFF_S = 30  # after a failed check, Homebox is not asked again for this long
BACKOFF_EMPTY_S = 5  # ... or this long when there is nothing saved to fall back on

type Found = list[Collection]

_RECONNECT = ApiError(
    409,
    "homebox_reconnect",
    "Homebox no longer accepts your key. Create a new one in Connections.",
)
_NOT_CONNECTED = ApiError(409, "homebox_reconnect", "Connect your Homebox account first.")
_NO_SERVER = ApiError(
    409, "server_not_configured", "An administrator has not set the Homebox server yet."
)
_UNAVAILABLE = ApiError(
    503, "homebox_unavailable", "Homebox could not be reached. Try again in a moment."
)
_NOT_FOUND = ApiError(404, "not_found", "Not found")


class Memberships:
    def __init__(self, db: Database, box: SecretBox, settings: SettingsStore) -> None:
        self._db = db
        self._box = box
        self._settings = settings
        self._locks: dict[int, asyncio.Lock] = {}  # one check at a time per person
        self._place_locks: dict[str, asyncio.Lock] = {}
        self._failed: dict[int, tuple[float, float, str, str]] = {}  # when, how long, key, server
        self._confirmed: dict[int, tuple[float, str, str]] = {}  # when, key, server of a success
        self._clock = time.monotonic

    async def list(self, user: User) -> tuple[Found, bool]:
        """(collections, stale): stale when Homebox could not be asked and an old answer is used."""
        return await self._ensure(user, RECHECK_S)

    async def require(self, user: User, collection_id: str) -> Collection:
        try:
            wanted = str(UUID(collection_id))
        except ValueError:
            raise _NOT_FOUND from None
        collections, _ = await self._ensure(user)
        for collection in collections:
            if collection.id == wanted:
                return collection
        # Not listed: it may have been shared a moment ago, so ask again unless just asked.
        collections, _ = await self._ensure(user, RECHECK_S)
        for collection in collections:
            if collection.id == wanted:
                return collection
        raise _NOT_FOUND  # someone else's collection looks like it does not exist

    async def saved(self, user: User, collection_id: str) -> bool:
        """Is the person in this collection by a confirmation that is recent enough to trust? Never
        asks Homebox, so it is safe on paths that must not wait for it."""
        rows, age = await self._rows(user.id)
        return 0 <= age <= FRESH_S and any(c.id == collection_id for c in rows)

    def place_lock(self, collection_id: str) -> asyncio.Lock:
        return self._place_locks.setdefault(collection_id, asyncio.Lock())

    async def client(self, user: User, collection_id: str) -> HomeboxClient:
        """A client for a collection that require() allowed. Refuses a key Homebox turned down."""
        url, ciphertext, rejected = await self._account(user.id)
        if not url:
            raise _NO_SERVER
        if ciphertext is None:
            raise _NOT_CONNECTED
        if rejected:
            raise _RECONNECT
        return self._make_client(user.id, url, ciphertext, collection_id)

    async def translate(self, user: User, collection_id: str, exc: HomeboxError) -> ApiError:
        """What a failed Homebox call means for the person. Nothing from Homebox's reply is used."""
        if isinstance(exc, HomeboxUnauthorized):
            return _RECONNECT  # the client already recorded it
        if isinstance(exc, HomeboxForbidden):
            # Access ended since the last check: forget it now instead of at the next one.
            await self._db.execute(
                "DELETE FROM memberships WHERE user_id = ? AND collection_id = ?",
                (user.id, collection_id),
            )
            return _NOT_FOUND
        if isinstance(exc, HomeboxNotFound):
            return _NOT_FOUND
        if isinstance(exc, HomeboxRejected):
            return ApiError(422, "homebox_rejected", "Homebox did not accept that.")
        if isinstance(exc, HomeboxUnavailable) and exc.maybe_done:
            return ApiError(
                503,
                "homebox_unavailable",
                "Homebox did not answer, so the change may have been made. Check before retrying.",
            )
        return _UNAVAILABLE

    # -- the check ----------------------------------------------------------------------------

    async def _ensure(self, user: User, max_age: float = FRESH_S) -> tuple[Found, bool]:
        rows, age = await self._rows(user.id)
        if rows and 0 <= age <= max_age:
            return rows, False
        async with self._locks.setdefault(user.id, asyncio.Lock()):
            for _ in range(3):
                # A check that finished while this one waited has already refreshed the rows.
                rows, age = await self._rows(user.id)
                if rows and 0 <= age <= max_age:
                    return rows, False
                url, ciphertext, rejected = await self._account(user.id)
                if not url:
                    raise _NO_SERVER
                if ciphertext is None:
                    raise _NOT_CONNECTED
                if not rows and self._confirmed_recently(user.id, url, ciphertext, max_age):
                    return [], False  # just asked and the answer was "none": not twice per request
                failure = _RECONNECT
                if not rejected:
                    failure = _UNAVAILABLE
                    if not self._recently_failed(user.id, url, ciphertext):
                        client = self._make_client(user.id, url, ciphertext, None)
                        try:
                            found = await self._ask(client, rows)
                        except HomeboxUnauthorized:
                            failure = _RECONNECT
                        except HomeboxError:
                            wait = BACKOFF_S if rows and 0 <= age <= STALE_S else BACKOFF_EMPTY_S
                            self._failed[user.id] = (self._clock(), wait, ciphertext, url)
                        else:
                            self._failed.pop(user.id, None)
                            if await self._replace(user.id, url, ciphertext, found):
                                self._confirmed[user.id] = (self._clock(), ciphertext, url)
                                return found, False
                            continue  # the key or the server changed meanwhile: ask again
                        # The call took a while: the person may have disconnected, swapped keys
                        # or the server may have changed. Then what was read before is not theirs.
                        now_url, now_key, _ = await self._account(user.id)
                        if now_key != ciphertext or not same_server(now_url, url):
                            continue
                        rows, age = await self._rows(user.id)
                if rows and 0 <= age <= STALE_S:
                    return rows, True
                raise failure
            raise _UNAVAILABLE

    def _confirmed_recently(self, user_id: int, url: str, ciphertext: str, max_age: float) -> bool:
        done = self._confirmed.get(user_id)
        if done is None:
            return False
        when, key, server = done
        return (
            key == ciphertext and same_server(server, url) and 0 <= self._clock() - when <= max_age
        )

    def _recently_failed(self, user_id: int, url: str, ciphertext: str) -> bool:
        """A check failed moments ago for this very key and server: do not wait for Homebox again.

        A new key or a different server is a different (key, server) pair, so connecting,
        disconnecting and a server change all start fresh without clearing anything.
        """
        failed = self._failed.get(user_id)
        if failed is None:
            return False
        when, wait, key, server = failed
        return key == ciphertext and same_server(server, url) and 0 <= self._clock() - when < wait

    @staticmethod
    async def _ask(client: HomeboxClient, saved: Found) -> Found:
        """Homebox's collection list. A key with no usable default collection gets a 403 from it,
        so ask again from inside each saved collection; only when every one refuses is the
        person out. Any other trouble on the way means "could not tell", never "removed"."""
        try:
            return await client.collections()
        except HomeboxForbidden:
            pass
        for collection in saved:
            try:
                return await client.collections(via=collection.id)
            except HomeboxForbidden:
                continue
        return []

    def _make_client(
        self, user_id: int, url: str, ciphertext: str, collection_id: str | None
    ) -> HomeboxClient:
        async def rejected() -> None:
            # Only where the stored key is still the one that was refused: a newer key is fine.
            await self._db.execute(
                "UPDATE users SET homebox_rejected_at = ? WHERE id = ? AND homebox_token = ?",
                (utcnow(), user_id, ciphertext),
            )

        return HomeboxClient(
            url, self._box.decrypt(ciphertext), collection_id, on_unauthorized=rejected
        )

    async def _account(self, user_id: int) -> tuple[str | None, str | None, bool]:
        row = await self._db.fetchone(
            "SELECT homebox_token, homebox_rejected_at FROM users WHERE id = ?", (user_id,)
        )
        url = self._settings.get().homebox_url
        if row is None:
            return url, None, False
        return url, row["homebox_token"], row["homebox_rejected_at"] is not None

    async def _rows(self, user_id: int) -> tuple[Found, float]:
        """The person's saved collections and the age in seconds of the oldest confirmation."""
        rows = await self._db.fetchall(
            "SELECT collection_id, name, checked_at FROM memberships WHERE user_id = ? "
            "ORDER BY name COLLATE NOCASE, collection_id",
            (user_id,),
        )
        if not rows:
            return [], 0.0
        oldest = min(datetime.fromisoformat(r["checked_at"]) for r in rows)
        found = [Collection(id=r["collection_id"], name=r["name"]) for r in rows]
        return found, (datetime.now(UTC) - oldest).total_seconds()

    async def _replace(self, user_id: int, url: str, ciphertext: str, found: Found) -> bool:
        """Save a successful check as the person's whole set, unless it is already out of date.

        Under the settings lock, which connect, disconnect and a server change also take, so
        "same key, same server" is still true when the rows are written.
        """

        async def write() -> bool:
            if not same_server(self._settings.get().homebox_url, url):
                return False
            row = await self._db.fetchone(
                "SELECT homebox_token FROM users WHERE id = ?", (user_id,)
            )
            if row is None or row["homebox_token"] != ciphertext:
                return False
            now = utcnow()
            await self._db.execute_atomic(
                [("DELETE FROM memberships WHERE user_id = ?", (user_id,))]
                + [
                    (
                        "INSERT INTO memberships (user_id, collection_id, name, checked_at) "
                        "VALUES (?, ?, ?, ?)",
                        (user_id, c.id, c.name, now),
                    )
                    for c in found
                ]
            )
            return True

        return await self._settings.run_exclusive(write)
