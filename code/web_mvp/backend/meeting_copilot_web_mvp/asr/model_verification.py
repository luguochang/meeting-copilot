"""Pinned model hashes shared by launchers and local ASR workers.

A receipt is only a cache for a successful verification against application
pins. It cannot supply or change an expected SHA. Cold starts defer previously
unseen files until a real engine needs them. Changed files are re-read.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Mapping


FUNASR_ONLINE_FILES = {
    "model.pt": "4fdfb48ed4471777c9a511e96a2acae17f77cac9d709cc756634622769192a64",
    "config.yaml": "35e6bf41f8c7eaf9a0f787af7fdc8fc5ed75fa8009ade7d3c2f3ef5bce20c648",
    "configuration.json": "1aae0f45e3e503f52512eee4798d241611a44cc732a7a91d2e2d2f65dd9755be",
    "am.mvn": "29b3c740a2c0cfc6b308126d31d7f265fa2be74f3bb095cd2f143ea970896ae5",
    "tokens.json": "2b20c2b12572d682afff84ce1c8d560f67b8b32a4c1f21567411d141ed352127",
    "seg_dict": "59a2ef803a3f1648ad03a2e1480db1c1ee0c0d7dc4ef4dbd16cea33944329022",
}
SHERPA_XASR_FILES = {
    "decoder.onnx": "a1cbc9eac2d5e3fb6617a218c67ad6daaa7f4e0fd225f08b2c22ab0413c8c257",
    "encoder.int8.onnx": "017e3cf23097302dbc57ebd72cf4a209cf55c367920669e2d9ce9c0381a96ddd",
    "joiner.int8.onnx": "aedb7fa697b2ab43f20499826fff7c997eea7d67db77be97769aeeeb726e63b3",
    "tokens.txt": "b818a60878b9aae978cbb8ad594acbd403d76d1af2e31ef4197c84e2dbdba27c",
}
_RECEIPT_VERSION = 1


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _receipt_path(directory: Path, data_dir: Path) -> Path:
    key = os.fsencode(os.path.normcase(directory.resolve()))
    return data_dir / "model-verification" / (hashlib.sha256(key).hexdigest() + ".json")


def _read_receipt(path: Path) -> dict:
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 64 * 1024:
            return {}
        if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            return {}
        data = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(data, dict) or data.get("version") != _RECEIPT_VERSION:
        return {}
    entries = data.get("entries")
    return entries if isinstance(entries, dict) else {}


def _write_receipt(path: Path, entries: dict) -> None:
    """Use a single atomic replace; the model directory may be read-only."""
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.parent.is_symlink():
            return
        with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf8", delete=False) as tmp:
            json.dump({"version": _RECEIPT_VERSION, "entries": entries}, tmp)
        try:
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    except OSError:
        # Without a writable ledger the next prepare must verify again.
        pass


def _fingerprint(path: Path, expected: str) -> dict:
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise FileNotFoundError(path)
    return {
        "sha256": expected, "size": info.st_size, "mtime_ns": info.st_mtime_ns,
        "ctime_ns": info.st_ctime_ns, "device": info.st_dev, "inode": info.st_ino,
    }


def _check_file(path: Path, expected: str, receipt: object, *, force: bool, defer_new: bool):
    before = _fingerprint(path, expected)
    if not force:
        if receipt == before:
            return before, None
        if receipt is None and defer_new:
            return None, "unverified"
    digest = sha256(path)
    if before != _fingerprint(path, expected):
        return None, "changed_during_verification"
    if digest != expected:
        return None, "sha256_mismatch"
    return before, None


def verify_model(
    directory: Path, files: Mapping[str, str], data_dir: Path, *,
    force: bool = False, defer_new: bool = False,
) -> list[str]:
    """Return an empty list only when every file matches a pinned digest.

    force=True is for explicit diagnostic/installation checks. Only idle
    launchers may use defer_new=True. An unverified model is never ready.
    """
    if not files:
        return ["empty_manifest"]
    path = _receipt_path(directory, data_dir)
    previous = _read_receipt(path)
    entries = {}
    errors = []
    for name, expected in files.items():
        try:
            item, problem = _check_file(
                directory / name, expected, previous.get(name), force=force, defer_new=defer_new,
            )
        except FileNotFoundError:
            item, problem = None, "missing"
        except OSError:
            item, problem = None, "unreadable"
        if problem:
            errors.append(f"{problem}:{name}")
        else:
            entries[name] = item
    if previous != entries:
        _write_receipt(path, entries)
    return errors
