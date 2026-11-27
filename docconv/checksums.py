"""checksums.py - SHA-256 fingerprints of files and data."""

import hashlib
from pathlib import Path


def sha256_of_file(path: Path) -> str:
    """Fingerprint a file, reading it 1 MB at a time to save memory."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_of_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()