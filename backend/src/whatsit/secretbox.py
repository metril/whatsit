import contextlib
import os
from pathlib import Path

from cryptography.fernet import Fernet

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
        return cls(path.read_bytes().strip())

    @staticmethod
    def _create(path: Path) -> None:
        # O_EXCL + mode: never readable by others, and never overwrites a concurrent writer's key.
        with contextlib.suppress(FileExistsError):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(Fernet.generate_key())

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, token: str) -> str:
        return self._fernet.decrypt(token.encode()).decode()
