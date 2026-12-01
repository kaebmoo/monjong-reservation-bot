import os
import stat
from contextlib import contextmanager
from pathlib import Path


class ConfigurationError(ValueError):
    """Only predefined, value-free messages may be shown to the operator."""


def private_directory(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ConfigurationError("State and log directories must be owner-only (chmod 700).")


@contextmanager
def private_file(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ConfigurationError("Private files must be regular, owner-only files (chmod 600).")
        yield handle
