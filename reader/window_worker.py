"""Bounded local native ONNX worker. Fixed binary messages, never pickle."""
import math
import os
import struct
import subprocess
import sys
import threading
import time

from .model_package import INPUT_SHAPES, OUTPUT_SHAPES, MAX_MODEL_BYTES
from .wheel_phase import PhaseEngineUnavailable

STARTUP_SECONDS = 12.0
RUN_SECONDS = 3.0
MEMORY_BYTES = 768 * 1024 * 1024
PIXEL_BYTES = 96 * 384
OUTPUT_BYTES = sum(math.prod(shape[1:]) * 4 for shape in OUTPUT_SHAPES.values())


def _read_exact(stream, size):
    out = bytearray()
    while len(out) < size:
        chunk = stream.read(size - len(out))
        if not chunk:
            raise EOFError("Window worker terminated")
        out.extend(chunk)
    return bytes(out)


def _write_all(stream, data):
    remaining = memoryview(data)
    while remaining:
        count = stream.write(remaining)
        if not count:
            raise OSError("Window worker write failed")
        remaining = remaining[count:]
    stream.flush()


def _restrict_resources():
    # Applied before importing numpy/onnxruntime or reading model bytes.
    # Linux is the official runtime; Windows development is time-bounded only.
    if sys.platform.startswith("linux"):
        import resource
        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        soft, _ = resource.getrlimit(resource.RLIMIT_AS)
        limits = [v for v in (MEMORY_BYTES, hard, soft) if v != resource.RLIM_INFINITY]
        cap = min(limits)
        resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def main():
    """Private subprocess entry point; all data comes via bounded pipes."""
    try:
        _restrict_resources()
        import numpy as np
        from .window_model import _session, _validate_nodes, _validated_outputs

        inp, out = sys.stdin.buffer, sys.stdout.buffer
        size, = struct.unpack("!I", _read_exact(inp, 4))
        if not 1 <= size <= MAX_MODEL_BYTES:
            raise ValueError("Unbounded model")
        session = _session(_read_exact(inp, size))
        if session.get_providers() != ["CPUExecutionProvider"]:
            raise ValueError("Unexpected model providers")
        _validate_nodes(session.get_inputs(), INPUT_SHAPES)
        _validate_nodes(session.get_outputs(), OUTPUT_SHAPES, dynamic_output=True)

        def infer(pixels):
            tensor = np.frombuffer(pixels, dtype=np.uint8).astype(np.float32)
            tensor = tensor.reshape(1,1,96,384) / np.float32(255)
            return _validated_outputs(session.run(list(OUTPUT_SHAPES), {"window": tensor}))

        # Prove actual finite shapes before advertising availability.
        infer(bytes([255]) * PIXEL_BYTES)
        _write_all(out, b"R")
        while True:
            command = inp.read(1)
            if not command or command == b"Q":
                return
            if command != b"I":
                raise ValueError("Invalid worker command")
            outputs = infer(_read_exact(inp, PIXEL_BYTES))
            _write_all(out, b"R")
            for name in OUTPUT_SHAPES:
                _write_all(out, outputs[name].astype("<f4", copy=False).tobytes())
    except Exception:
        # Never emit model metadata, paths, or native errors to service logs.
        sys.exit(1)


class WindowWorker:
    """One trusted model; no restart, fallback or request pathname."""
    def __init__(self, artifact, *, _command=None, startup_seconds=STARTUP_SECONDS,
                 run_seconds=RUN_SECONDS):
        self._process = None
        self._closed = False
        self._exchange_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._run_seconds = run_seconds
        try:
            if not isinstance(artifact, bytes) or not 1 <= len(artifact) <= MAX_MODEL_BYTES:
                raise ValueError("Invalid model bytes")
            # Preserve the trusted interpreter's imports (including Windows
            # embedded Python in development); no request data enters argv.
            command = _command or [
                sys.executable, "-B", "-c",
                "import sys; sys.path[:]=" + repr(sys.path)
                + "; from reader.window_worker import main; main()",
            ]
            env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR") if k in os.environ}
            env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
            deadline = time.monotonic() + startup_seconds
            self._process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, bufsize=0, env=env,
                                             close_fds=True, shell=False)
            self._exchange((struct.pack("!I", len(artifact)), artifact), 0, deadline)
        except Exception:
            self.close()
            raise PhaseEngineUnavailable("Local window model unavailable") from None

    @property
    def available(self):
        return not self._closed and self._process is not None and self._process.poll() is None

    def _exchange(self, chunks, output_size, deadline):
        wait = max(0, deadline - time.monotonic())
        if not self._exchange_lock.acquire(timeout=wait):
            raise PhaseEngineUnavailable("Window worker busy")
        try:
            if not self.available:
                raise PhaseEngineUnavailable("Window worker unavailable")
            result = []
            done = threading.Event()

            # Pipe writes can block too (including startup model transfer).
            # A watchdog kills the subprocess, releasing both ends of I/O.
            def transport():
                try:
                    for part in chunks:
                        _write_all(self._process.stdin, part)
                    if _read_exact(self._process.stdout, 1) != b"R":
                        raise ValueError("Window worker protocol error")
                    result.append(_read_exact(self._process.stdout, output_size))
                except Exception:
                    result.clear()
                finally:
                    done.set()

            io = threading.Thread(target=transport, daemon=True)
            io.start()
            if (not done.wait(max(0, deadline - time.monotonic()))
                    or not result or time.monotonic() >= deadline or not self.available):
                self.close()
                io.join(timeout=.2)
                raise PhaseEngineUnavailable("Window worker unavailable")
            return result[0]
        finally:
            self._exchange_lock.release()

    def infer(self, pixels, deadline=None):
        try:
            import numpy as np
            if not isinstance(pixels, bytes) or len(pixels) != PIXEL_BYTES:
                raise ValueError("Wrong input")
            bound = time.monotonic() + self._run_seconds
            if deadline is not None:
                bound = min(bound, deadline)
            data = self._exchange((b"I", pixels), OUTPUT_BYTES, bound)
            outputs = {}
            offset = 0
            for name, shape in OUTPUT_SHAPES.items():
                size = math.prod(shape[1:]) * 4
                value = np.frombuffer(data[offset:offset+size], dtype="<f4").reshape(shape[1:])
                if not np.isfinite(value).all():
                    raise ValueError("Malformed output")
                outputs[name] = value
                offset += size
            return outputs
        except Exception:
            self.close()
            raise PhaseEngineUnavailable("Window diagnostic inference unavailable") from None

    def close(self):
        """End native work immediately, even during a blocked pipe exchange."""
        with self._close_lock:
            self._closed = True
            process = self._process
            if process is not None:
                try:
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                finally:
                    for stream in (process.stdin, process.stdout):
                        try:
                            stream.close()
                        except OSError:
                            pass
