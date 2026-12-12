import stat

import pytest

from whatsit.db import Database
from whatsit.secretbox import SecretBox
from whatsit.settings import SettingsStore


def test_secret_roundtrip_and_key_mode_0600(tmp_path):
    box = SecretBox.open(tmp_path, has_secrets=False)
    token = box.encrypt("hunter2")
    assert token != "hunter2"
    assert box.decrypt(token) == "hunter2"
    assert stat.S_IMODE((tmp_path / "secret.key").stat().st_mode) == 0o600
    # A second open reuses the same key.
    assert SecretBox.open(tmp_path, has_secrets=True).decrypt(token) == "hunter2"


def test_missing_key_with_secrets_refuses_to_start(tmp_path):
    with pytest.raises(RuntimeError, match="secret.key"):
        SecretBox.open(tmp_path, has_secrets=True)
    assert not (tmp_path / "secret.key").exists()


async def test_secret_is_not_plaintext_in_db_file(tmp_path):
    db = await Database.open(tmp_path / "w.db")
    store = await SettingsStore.load(db, SecretBox.open(tmp_path, has_secrets=False))
    await store.update(
        {"labelmaker_key": "plain-secret-xyz", "public_url": "https://a.example.com"}
    )
    assert store.get().labelmaker_key == "plain-secret-xyz"
    raw = (tmp_path / "w.db").read_bytes()
    wal = tmp_path / "w.db-wal"
    raw += wal.read_bytes() if wal.exists() else b""
    assert b"a.example.com" in raw  # proves we looked at the right bytes
    assert b"plain-secret-xyz" not in raw
    await db.close()


def test_creation_leaves_no_temp_files(tmp_path):
    SecretBox.open(tmp_path, has_secrets=False)
    assert [p.name for p in tmp_path.iterdir()] == ["secret.key"]


@pytest.mark.parametrize("content", [b"", b"  \n", b"not-a-fernet-key"])
def test_empty_or_malformed_key_stops_startup(tmp_path, content):
    (tmp_path / "secret.key").write_bytes(content)
    with pytest.raises(RuntimeError, match="secret.key"):
        SecretBox.open(tmp_path, has_secrets=False)


def test_verify_detects_wrong_key(tmp_path):
    a = (
        SecretBox.open(tmp_path / "a", has_secrets=False)
        if (tmp_path / "a").mkdir() is None
        else None
    )
    (tmp_path / "b").mkdir()
    b = SecretBox.open(tmp_path / "b", has_secrets=False)
    a.verify(a.encrypt("x"))
    with pytest.raises(RuntimeError, match="secret.key"):
        b.verify(a.encrypt("x"))
