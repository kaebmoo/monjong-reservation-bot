from dataclasses import dataclass
from pathlib import Path

from .security import ConfigurationError, private_file

# Local simulation limit. The live site's size and type limits still need confirmation.
MAX_SIMULATION_SIZE = 5 * 1024 * 1024
SIGNATURES = {
    ".jpg": ("image/jpeg", b"\xff\xd8\xff"),
    ".jpeg": ("image/jpeg", b"\xff\xd8\xff"),
    ".png": ("image/png", b"\x89PNG\r\n\x1a\n"),
}


@dataclass(frozen=True, repr=False)
class Document:
    name: str
    mime_type: str
    content: bytes


def load_document(path: Path) -> Document:
    spec = SIGNATURES.get(path.suffix.lower())
    if spec is None:
        raise ConfigurationError("Use a JPEG or PNG identification image for local validation.")
    mime_type, signature = spec
    try:
        with private_file(path) as handle:
            content = handle.read(MAX_SIMULATION_SIZE + 1)
    except OSError as exc:
        raise ConfigurationError("The identification image cannot be read.") from exc
    if len(content) > MAX_SIMULATION_SIZE or not content.startswith(signature) or content == signature:
        raise ConfigurationError("The identification image must match its extension and be at most 5 MiB.")
    return Document(f"identification{path.suffix.lower()}", mime_type, content)


def load_configured_document(env: dict[str, str]) -> Document:
    if not env.get("ID_CARD_FILE_PATH"):
        raise ConfigurationError("Set ID_CARD_FILE_PATH in .env.")
    return load_document(Path(env["ID_CARD_FILE_PATH"]).expanduser())
