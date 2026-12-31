"""Trusted local-only window model packages. Integrity is not qualification."""
from dataclasses import dataclass,replace
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from .wheel_phase import PhaseEngineUnavailable

PACKAGE_DIR = Path("/opt/wmr-model-package")
MANIFEST_ENV = "WMR_WINDOW_MODEL_MANIFEST_SHA256"
MAX_MANIFEST_BYTES = 16 * 1024
MAX_MODEL_BYTES = 64 * 1024 * 1024
CONTRACT = "wheel-window-v1"
PREPROCESSING = "min-rgb-bilinear-unit-float-v1"
SEMANTICS = "presence-digit-phase-logits-center-offset-v1"
INPUT_SHAPES = {"window": (-1, 1, 96, 384)}
OUTPUT_SHAPES = {"presence": (-1, 96), "digit": (-1, 11, 96),
                 "phase": (-1, 101, 96), "center_offset": (-1, 96)}


def canonical_sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


@dataclass(frozen=True)
class WindowModelSpec:
    model_id: str
    size: int
    sha256: str
    manifest_sha256: str | None = None

    @classmethod
    def from_manifest(cls, raw: bytes):
        def object_pairs(pairs):
            value = {}
            for key, entry in pairs:
                if key in value:
                    raise ValueError("Duplicate manifest key")
                value[key] = entry
            return value

        def reject_constant(_):
            raise ValueError("Nonfinite manifest value")

        def same_shapes(actual, expected):
            return (isinstance(actual, dict) and actual.keys() == expected.keys()
                    and all(isinstance(actual[name], list)
                            and all(type(v) is int for v in actual[name])
                            and tuple(actual[name]) == shape for name, shape in expected.items()))

        try:
            if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_MANIFEST_BYTES:
                raise ValueError("Manifest size")
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=object_pairs,
                              parse_constant=reject_constant)
            if (not isinstance(data, dict) or set(data) != {
                    "schema", "model_id", "engine_contract", "artifact", "size", "sha256",
                    "input_shapes", "output_shapes", "dtype", "preprocessing", "output_semantics"}
                    or type(data["schema"]) is not int or data["schema"] != 1
                    or data["artifact"] != "model.onnx" or data["dtype"] != "float32"
                    or data["preprocessing"] != PREPROCESSING or data["engine_contract"] != CONTRACT
                    or data["output_semantics"] != SEMANTICS
                    or not same_shapes(data["input_shapes"], INPUT_SHAPES)
                    or not same_shapes(data["output_shapes"], OUTPUT_SHAPES)
                    or not isinstance(data["model_id"], str)
                    or re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", data["model_id"]) is None
                    or type(data["size"]) is not int or not 1 <= data["size"] <= MAX_MODEL_BYTES
                    or not canonical_sha(data["sha256"])):
                raise ValueError("Model package manifest schema")
            return cls(data["model_id"], data["size"], data["sha256"])
        except (ValueError, KeyError, TypeError, UnicodeError, RecursionError):
            raise PhaseEngineUnavailable("Invalid trusted model manifest") from None


def verified_local_bytes(path: Path, sha256: str, *, size: int | None, limit: int) -> bytes:
    """Verify precisely the bounded regular-file bytes passed to native loader."""
    if (not path.is_absolute() or not canonical_sha(sha256)
            or type(limit) is not int or not 1 <= limit <= MAX_MODEL_BYTES
            or (size is not None and (type(size) is not int or not 1 <= size <= limit))):
        raise PhaseEngineUnavailable("Invalid trusted model identity")
    try:
        if path.is_symlink():
            raise PhaseEngineUnavailable("Model artifact must be a regular file")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not 1 <= info.st_size <= limit:
                raise PhaseEngineUnavailable("Model artifact is not a bounded regular file")
            if size is not None and info.st_size != size:
                raise PhaseEngineUnavailable("Model artifact size mismatch")
            raw = stream.read((size if size is not None else limit) + 1)
        if (not 1 <= len(raw) <= limit or (size is not None and len(raw) != size)
                or hashlib.sha256(raw).hexdigest() != sha256):
            raise PhaseEngineUnavailable("Model artifact identity mismatch")
        return raw
    except OSError:
        raise PhaseEngineUnavailable("Trusted model artifact unavailable") from None


def load_package(package_dir: Path, manifest_sha256: str) -> tuple[WindowModelSpec, bytes]:
    # Directory is a fixed operator-owned local mount, not a request path.
    if not package_dir.is_absolute() or package_dir.is_symlink():
        raise PhaseEngineUnavailable("Invalid trusted model package directory")
    manifest = verified_local_bytes(package_dir / "manifest.json", manifest_sha256,
                                    size=None, limit=MAX_MANIFEST_BYTES)
    spec = WindowModelSpec.from_manifest(manifest)
    artifact = verified_local_bytes(package_dir / "model.onnx", spec.sha256,
                                    size=spec.size, limit=MAX_MODEL_BYTES)
    return replace(spec,manifest_sha256=manifest_sha256), artifact
