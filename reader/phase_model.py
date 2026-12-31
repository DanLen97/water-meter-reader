"""Opt-in local wheel phase packages; compatibility is not qualification."""
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import time

from PIL import Image, ImageChops, ImageOps

from .model_package import (PACKAGE_DIR, MAX_MANIFEST_BYTES, MAX_MODEL_BYTES,
                            canonical_sha, verified_local_bytes)
from .wheel_phase import PhaseEngineUnavailable
from .phase_model_worker import PhaseModelWorker, PhaseModelProfile

PHASE_MANIFEST_ENV = "WMR_PHASE_MODEL_MANIFEST_SHA256"
PREPROCESSING = "min-rgb-bilinear-autocontrast-1pct-unit-float-v1"


@dataclass(frozen=True)
class PhaseModelSpec:
    model_id: str
    profile: PhaseModelProfile
    size: int
    sha256: str

    @classmethod
    def from_manifest(cls, raw):
        def pairs(entries):
            result = {}
            for key, value in entries:
                if key in result:
                    raise ValueError("Duplicate key")
                result[key] = value
            return result

        def reject_constant(_):
            raise ValueError("Nonfinite manifest")

        def shapes(actual, expected):
            return (isinstance(actual, dict) and actual.keys() == expected.keys()
                    and all(isinstance(actual[k], list)
                            and all(type(v) is int for v in actual[k])
                            and tuple(actual[k]) == shape for k, shape in expected.items()))

        try:
            if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_MANIFEST_BYTES:
                raise ValueError("Manifest size")
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=reject_constant)
            if (not isinstance(data, dict) or set(data) != {
                    "schema", "model_id", "engine_contract", "artifact", "size", "sha256",
                    "input_shapes", "output_shapes", "dtype", "preprocessing", "output_semantics"}
                    or type(data["schema"]) is not int or data["schema"] != 1
                    or data["artifact"] != "model.onnx" or data["dtype"] != "float32"
                    or data["preprocessing"] != PREPROCESSING
                    or not isinstance(data["model_id"], str)
                    or re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", data["model_id"]) is None
                    or type(data["size"]) is not int or not 1 <= data["size"] <= MAX_MODEL_BYTES
                    or not canonical_sha(data["sha256"])):
                raise ValueError("Invalid manifest")
            profile = PhaseModelProfile(data["engine_contract"])
            if (not shapes(data["input_shapes"], profile.inputs)
                    or not shapes(data["output_shapes"], profile.outputs)
                    or data["output_semantics"] != profile.output_semantics):
                raise ValueError("Wrong contract")
            return cls(data["model_id"], profile, data["size"], data["sha256"])
        except (ValueError, KeyError, TypeError, UnicodeError, RecursionError):
            raise PhaseEngineUnavailable("Invalid trusted phase model manifest") from None


def phase_log_masses(values, profile):
    """No mean across captures and no normalization of known bins alone."""
    if (not isinstance(values, tuple) or len(values) != profile.outputs["logits"][1]
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in values)):
        raise PhaseEngineUnavailable("Invalid phase distribution")
    if profile is PhaseModelProfile.PAIRED_LOG_MASS:
        if any(v > 0 for v in values) or math.fsum(math.exp(v) for v in values) > 1.000001:
            raise PhaseEngineUnavailable("Invalid log mass")
        return values
    peak = max(values)
    relative = tuple(v - peak for v in values)
    normalizer = math.log(math.fsum(math.exp(v) for v in relative))
    return tuple(v - normalizer for v in relative[:100])


class PackagedPhaseModel:
    """One bounded CPU worker, with the same optical evidence seam as any wheel engine."""
    def __init__(self, spec, artifact):
        self._spec = spec
        self._worker = PhaseModelWorker(artifact, spec.profile)

    @property
    def model_id(self):
        return self._spec.model_id

    @property
    def available(self):
        return self._worker.available

    def close(self):
        self._worker.close()

    @staticmethod
    def _prepare(image, size):
        r, g, b = image.split()
        gray = ImageChops.darker(ImageChops.darker(r, g), b)
        return ImageOps.autocontrast(gray.resize(size, Image.Resampling.BILINEAR), cutoff=1).tobytes()

    def infer(self, cell, context, deadline=None):
        if (not isinstance(cell, Image.Image) or not isinstance(context, Image.Image)
                or cell.mode != "RGB" or context.mode != "RGB"
                or not 24 <= cell.width <= 512 or not 32 <= cell.height <= 512
                or not .4 <= cell.width / cell.height <= .9
                or context.size != (cell.width * 2, cell.height)
                or context.crop((cell.width//2, 0, cell.width//2+cell.width, cell.height)).tobytes() != cell.tobytes()):
            raise PhaseEngineUnavailable("Invalid phase model input")
        if not self.available or (deadline is not None and time.monotonic() >= deadline):
            raise PhaseEngineUnavailable("Phase model unavailable")
        pixels = self._prepare(cell, (32, 48))
        if self._spec.profile is PhaseModelProfile.PAIRED_LOG_MASS:
            pixels += self._prepare(context, (64, 48))
        try:
            return phase_log_masses(self._worker.infer(pixels, deadline), self._spec.profile)
        except PhaseEngineUnavailable:
            self.close()
            raise


def load_phase_model(package_dir: Path, manifest_sha256: str):
    """Verify exact bounded bytes before a native loader sees them."""
    if not isinstance(package_dir, Path) or not package_dir.is_absolute() or package_dir.is_symlink():
        raise PhaseEngineUnavailable("Invalid trusted phase model directory")
    raw = verified_local_bytes(package_dir / "manifest.json", manifest_sha256,
                               size=None, limit=MAX_MANIFEST_BYTES)
    spec = PhaseModelSpec.from_manifest(raw)
    artifact = verified_local_bytes(package_dir / "model.onnx", spec.sha256,
                                    size=spec.size, limit=MAX_MODEL_BYTES)
    return PackagedPhaseModel(spec, artifact)


def configured_phase_model():
    digest = os.environ.get(PHASE_MANIFEST_ENV)
    if not digest:
        return None
    try:
        return load_phase_model(PACKAGE_DIR, digest)
    except PhaseEngineUnavailable:
        return None
