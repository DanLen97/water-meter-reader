"""Optional local stock Tesseract CLI adapter, with fixed args and no files."""
import csv
from dataclasses import dataclass, field
import hashlib
import io
import math
import os
from pathlib import Path
import subprocess
import threading
from PIL import Image

from .roller import DigitReading, EngineUnavailable

# Official tessdata_fast eng installed in the evaluated environment.
ENG_SIZE = 4_113_088
ENG_SHA256 = "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2"
MAX_OUTPUT = 16_384
TIMEOUT = 2.0
_HEADER = ["level", "page_num", "block_num", "par_num", "line_num", "word_num",
           "left", "top", "width", "height", "conf", "text"]


@dataclass
class TesseractDigitEngine:
    """Paths provided by trusted application installation, never a meter/API.

    Deployment owns installation, integrity and overall process concurrency.
    No network/model download, shell, image filename, or learned-on-read state.
    """
    executable: Path
    tessdata_dir: Path
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _verified: bool = field(default=False, init=False, repr=False)

    def recognize(self, image: Image.Image) -> DigitReading | None:
        if image.mode != "L" or image.size != (176, 240):
            raise EngineUnavailable("Invalid prepared OCR input")
        # No unbounded queue inside the adapter. Scheduler can retry later.
        if not self._lock.acquire(blocking=False):
            raise EngineUnavailable("OCR engine busy")
        try:
            self._verify_installation()
            payload = io.BytesIO()
            image.save(payload, format="PNG")
            if payload.tell() > 65_536:
                raise EngineUnavailable("OCR input exceeds bound")
            args = [str(self.executable), "stdin", "stdout", "--tessdata-dir",
                    str(self.tessdata_dir), "-l", "eng", "--psm", "10",
                    "--dpi", "300", "-c", "tessedit_char_whitelist=0123456789",
                    "-c", "classify_enable_learning=0", "tsv"]
            raw = self._run(args, payload.getvalue())
            return self._parse(raw)
        finally:
            self._lock.release()

    def _verify_installation(self) -> None:
        if self._verified:
            return
        model = self.tessdata_dir / "eng.traineddata"
        try:
            if (not self.executable.is_absolute() or not self.tessdata_dir.is_absolute()
                    or not self.executable.is_file() or model.stat().st_size != ENG_SIZE):
                raise EngineUnavailable("Stock OCR installation unavailable")
            with model.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if digest != ENG_SHA256:
                raise EngineUnavailable("Unexpected stock OCR model")
        except OSError:
            raise EngineUnavailable("Stock OCR installation unavailable") from None
        self._verified = True

    @staticmethod
    def _run(args: list[str], payload: bytes) -> bytes:
        env = os.environ.copy()
        env.pop("TESSDATA_PREFIX", None)
        env.update({"OMP_THREAD_LIMIT": "1", "OMP_NUM_THREADS": "1", "LC_ALL": "C"})
        try:
            child = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=env, shell=False)
        except OSError:
            raise EngineUnavailable("OCR launch failed") from None
        parts: list[bytes] = []
        problems: list[bool] = []

        def send() -> None:
            try:
                assert child.stdin is not None
                with child.stdin:
                    child.stdin.write(payload)
            except OSError:
                problems.append(True)

        def receive() -> None:
            try:
                assert child.stdout is not None
                with child.stdout:
                    output = child.stdout.read(MAX_OUTPUT + 1)
                if len(output) > MAX_OUTPUT:
                    problems.append(True)
                    child.kill()
                else:
                    parts.append(output)
            except OSError:
                problems.append(True)

        threads = [threading.Thread(target=send, daemon=True),
                   threading.Thread(target=receive, daemon=True)]
        for thread in threads:
            thread.start()
        timed_out = False
        try:
            child.wait(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            for thread in threads:
                thread.join(timeout=0.25)
        if (timed_out or child.returncode != 0 or problems or not parts
                or any(thread.is_alive() for thread in threads)):
            raise EngineUnavailable("OCR response unavailable")
        return parts[0]

    @staticmethod
    def _parse(raw: bytes) -> DigitReading | None:
        try:
            rows = list(csv.reader(io.StringIO(raw.decode("utf-8")), delimiter="\t"))
            if not rows or rows[0] != _HEADER:
                return None
            words = []
            for row in rows[1:]:
                if len(row) != 12 or row[0] not in ("1", "2", "3", "4", "5"):
                    return None
                if row[0] == "5":
                    words.append(row)
                elif row[-1]:
                    return None
            if len(words) != 1:
                return None
            text = words[0][-1]
            confidence = float(words[0][-2])
            if (len(text) != 1 or text not in "0123456789"
                    or not math.isfinite(confidence) or not 0 <= confidence <= 100):
                return None
            return DigitReading(text, confidence)
        except (UnicodeError, ValueError, csv.Error):
            return None
