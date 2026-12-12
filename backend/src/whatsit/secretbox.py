import contextlib
import os
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

KEY_FILE = "secret.key"


class SecretBox:
    def __init__(self, key: bytes) -> None:
        self._fernet = Fernet(key)

    @classmethod
    def open(cls, data_dir: Path, has_secrets: bool) -> "SecretBox":
        """has_secrets: the database holds encrypted values a new key could not read."""
        path = data_dir / KEY_FILE
        if not path.exists():
            if has_secrets:
                raise RuntimeError(
                    f"{path} is missing but the database holds encrypted values. "
                    f"Restore {KEY_FILE} from a backup; a new key would make them unreadable."
                )
            cls._create(path)
        try:
            return cls(path.read_bytes().strip())
        except ValueError:
            raise RuntimeError(
                f"{path} is empty or not a valid key. Restore {KEY_FILE} from a backup."
            ) from None

    @staticmethod
    def _create(path: Path) -> None:
        # Write and fsync a private temp file, then link it into place: the key file never
        # exists half-written, and an existing key is never overwritten.
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{KEY_FILE}.")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(Fernet.generate_key())
                f.flush()
                os.fsync(f.fileno())
            with contextlib.suppress(FileExistsError):
                os.link(tmp, path)
        finally:
            os.unlink(tmp)
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, token: str) -> str:
        return self._fernet.decrypt(token.encode()).decode()

    def verify(self, token: str) -> None:
        """Raise if this key cannot read a value already stored in the database."""
        try:
            self.decrypt(token)
        except InvalidToken:
            raise RuntimeError(
                f"{KEY_FILE} cannot decrypt values stored in the database. "
                f"It is not the key they were encrypted with; restore the original {KEY_FILE}."
            ) from None
