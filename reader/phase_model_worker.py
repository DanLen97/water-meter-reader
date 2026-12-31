"""Fixed binary subprocess protocol for compatible wheel phase contracts."""
from enum import Enum
import math
import struct
import sys
import time

from .model_package import MAX_MODEL_BYTES
from .wheel_phase import PhaseEngineUnavailable
from .window_worker import WindowWorker, STARTUP_SECONDS, RUN_SECONDS, _read_exact, _write_all, _restrict_resources


class PhaseModelProfile(str, Enum):
    PAIRED_LOG_MASS = "wheel-paired-logmass-v1"
    SINGLE_UNKNOWN_LOGITS = "wheel-single-unknown-logits-v1"

    @property
    def inputs(self):
        result = {"cells": (1, 1, 48, 32)}
        if self is self.PAIRED_LOG_MASS:
            result["context"] = (1, 1, 48, 64)
        return result

    @property
    def outputs(self):
        if self is self.PAIRED_LOG_MASS:
            return {"logits": (1, 100), "embedding": (1, 512)}
        return {"logits": (1, 101)}

    @property
    def output_semantics(self):
        if self is self.PAIRED_LOG_MASS:
            return "phase-0-through-99-log-mass"
        return "phase-0-through-99-plus-unknown-100-class-logits"

    @property
    def pixel_bytes(self):
        return sum(math.prod(shape) for shape in self.inputs.values())


def main(profile_value):
    try:
        _restrict_resources()
        import numpy as np
        from .window_model import _session, _validate_nodes
        from .phase_model import phase_log_masses
        profile = PhaseModelProfile(profile_value)
        inp, out = sys.stdin.buffer, sys.stdout.buffer
        size, = struct.unpack("!I", _read_exact(inp, 4))
        if not 1 <= size <= MAX_MODEL_BYTES:
            raise ValueError("Unbounded model")
        session = _session(_read_exact(inp, size))
        if session.get_providers() != ["CPUExecutionProvider"]:
            raise ValueError("Non-CPU model")
        _validate_nodes(session.get_inputs(), profile.inputs)
        _validate_nodes(session.get_outputs(), profile.outputs)

        def infer(pixels):
            offset = 0
            inputs = {}
            for name, shape in profile.inputs.items():
                length = math.prod(shape)
                array = np.frombuffer(pixels[offset:offset+length], dtype=np.uint8)
                inputs[name] = array.astype(np.float32).reshape(shape) / np.float32(255)
                offset += length
            outputs = session.run(list(profile.outputs), inputs)
            if not isinstance(outputs, (tuple, list)) or len(outputs) != len(profile.outputs):
                raise ValueError("Wrong output count")
            for value, shape in zip(outputs, profile.outputs.values()):
                if (not isinstance(value, np.ndarray) or value.dtype != np.float32
                        or value.shape != shape or not np.isfinite(value).all()):
                    raise ValueError("Invalid native output")
            logits = outputs[0][0]
            phase_log_masses(tuple(float(v) for v in logits), profile)
            return logits.astype("<f4", copy=False).tobytes()

        infer(bytes([255]) * profile.pixel_bytes)
        _write_all(out, b"R")
        while True:
            command = inp.read(1)
            if not command or command == b"Q":
                return
            if command != b"I":
                raise ValueError("Invalid worker command")
            result = infer(_read_exact(inp, profile.pixel_bytes))
            _write_all(out, b"R")
            _write_all(out, result)
    except Exception:
        sys.exit(1)


class PhaseModelWorker(WindowWorker):
    """Reuse the bounded transport/watchdog, not the window tensor protocol."""
    def __init__(self, artifact, profile, *, _command=None,
                 startup_seconds=STARTUP_SECONDS, run_seconds=RUN_SECONDS):
        if not isinstance(profile, PhaseModelProfile):
            raise PhaseEngineUnavailable("Unsupported phase model contract")
        self.profile = profile
        command = _command or [sys.executable, "-B", "-c",
                   "import sys; sys.path[:]=" + repr(sys.path)
                   + "; from reader.phase_model_worker import main; main(sys.argv[1])",
                   profile.value]
        super().__init__(artifact, _command=command, startup_seconds=startup_seconds, run_seconds=run_seconds)

    def infer(self, pixels, deadline=None):
        try:
            if not isinstance(pixels, bytes) or len(pixels) != self.profile.pixel_bytes:
                raise ValueError("Wrong input")
            bound = time.monotonic() + self._run_seconds
            if deadline is not None:
                bound = min(bound, deadline)
            count = self.profile.outputs["logits"][1]
            data = self._exchange((b"I", pixels), count * 4, bound)
            values = struct.unpack("<" + str(count) + "f", data)
            if not all(math.isfinite(v) for v in values):
                raise ValueError("Nonfinite model output")
            return values
        except Exception:
            self.close()
            raise PhaseEngineUnavailable("Phase model inference unavailable") from None
