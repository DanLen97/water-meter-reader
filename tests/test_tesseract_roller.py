"""Public stock CLI adapter tests. No camera, no external inference."""
from pathlib import Path
import shutil

from PIL import Image, ImageDraw, ImageFont

from reader.roller import RollerPolicy, recognize_roller
from reader.tesseract_roller import TesseractDigitEngine


def test_missing_stock_installation_returns_no_candidate():
    engine = TesseractDigitEngine(Path("/no/such/tesseract"), Path("/no/such/tessdata"))
    image = Image.new("RGB", (32, 48), "white")
    ImageDraw.Draw(image).line([(7, 11), (24, 11), (13, 36)], fill="black", width=5)
    result = recognize_roller(image, "dark_on_light", engine, RollerPolicy(),
                              alignment_valid=True)
    assert result.candidate is None
    assert result.status == "engine_unavailable"


def _stock_engine():
    import hashlib
    import subprocess
    import unittest

    binary = shutil.which("tesseract")
    data = Path("/usr/share/tesseract-ocr/5/tessdata")
    font = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
    if not binary or not (data / "eng.traineddata").is_file() or not font.is_file():
        raise unittest.SkipTest("Optional stock Tesseract fixture not installed")
    from reader.tesseract_roller import ENG_SHA256
    with (data / "eng.traineddata").open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != ENG_SHA256:
            raise unittest.SkipTest("Exact evaluated stock English model unavailable")
    version = subprocess.run([binary, "--version"], capture_output=True,
                             timeout=2, check=False)
    if not version.stdout.startswith(b"tesseract 5.5.0\n"):
        raise unittest.SkipTest("Exact evaluated stock OCR version unavailable")
    return TesseractDigitEngine(Path(binary).resolve(), data), font


def test_stock_local_engine_returns_single_digit_candidate():
    engine, font = _stock_engine()
    image = Image.new("RGB", (32, 48), "white")
    ImageDraw.Draw(image).text((16, 24), "7", font=ImageFont.truetype(str(font), 34),
                               anchor="mm", fill="black")
    result = recognize_roller(image, "dark_on_light", engine,
                              RollerPolicy(min_confidence=90), alignment_valid=True)
    assert result.candidate == 7
    assert result.status == "settled_candidate"
    assert 90 <= result.confidence <= 100


def test_stock_local_engine_respects_known_inverse_polarity():
    engine, font = _stock_engine()
    image = Image.new("RGB", (32, 48), "black")
    ImageDraw.Draw(image).text((16, 24), "0", font=ImageFont.truetype(str(font), 34),
                               anchor="mm", fill="white")
    result = recognize_roller(image, "light_on_dark", engine,
                              RollerPolicy(min_confidence=90), alignment_valid=True)
    assert result.candidate in (None, 0)
    assert result.status in ("low_confidence", "settled_candidate")
    # Same threshold, known good contrast/polarity can still yield a candidate.
    image = Image.new("RGB", (32, 48), "black")
    ImageDraw.Draw(image).text((16, 24), "7", font=ImageFont.truetype(str(font), 34),
                               anchor="mm", fill="white")
    result = recognize_roller(image, "light_on_dark", engine,
                              RollerPolicy(min_confidence=90), alignment_valid=True)
    assert result.candidate == 7
    assert result.status == "settled_candidate"


def _fixture_executable(directory, script):
    # Test controlled executable only; no shell, network or real imagery.
    import os
    import sys
    import unittest

    if os.name != "posix":
        raise unittest.SkipTest("POSIX fixture executable")
    path = Path(directory) / "fixture-ocr"
    path.write_text(f"#!{sys.executable}\n" + script)
    path.chmod(0o700)
    return path


def test_bounded_cli_rejects_multiple_words_or_malformed_output():
    import tempfile

    engine, _ = _stock_engine()
    image = Image.new("RGB", (32, 48), "white")
    ImageDraw.Draw(image).line([(7, 11), (24, 11), (13, 36)], fill="black", width=5)
    header = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
    words = ["5\t1\t1\t1\t1\t1\t30\t30\t40\t60\t99\t7",
             "5\t1\t1\t1\t1\t2\t60\t30\t40\t60\t99\t9"]
    with tempfile.TemporaryDirectory() as tmp:
        executable = _fixture_executable(tmp, "import sys\nsys.stdin.buffer.read()\n"
                                         f"print({chr(10).join([header, *words])!r})\n")
        adapter = TesseractDigitEngine(executable, engine.tessdata_dir)
        result = recognize_roller(image, "dark_on_light", adapter,
                                  RollerPolicy(), alignment_valid=True)
        assert result.status == "unreadable"
        assert result.candidate is None


def test_timeout_and_oversized_cli_output_fail_closed():
    import tempfile
    import time

    engine, _ = _stock_engine()
    image = Image.new("RGB", (32, 48), "white")
    ImageDraw.Draw(image).line([(7, 11), (24, 11), (13, 36)], fill="black", width=5)
    for script in ("import sys,time\nsys.stdin.buffer.read()\ntime.sleep(10)\n",
                   "import sys\nsys.stdin.buffer.read()\nsys.stdout.write('x'*20000)\n"):
        with tempfile.TemporaryDirectory() as tmp:
            executable = _fixture_executable(tmp, script)
            adapter = TesseractDigitEngine(executable, engine.tessdata_dir)
            start = time.monotonic()
            result = recognize_roller(image, "dark_on_light", adapter,
                                      RollerPolicy(), alignment_valid=True)
            assert result.status == "engine_unavailable"
            assert result.candidate is None
            assert time.monotonic() - start < 5

def load_tests(loader, tests, pattern):
    """Include the pure functions in the project's unittest discovery."""
    import unittest
    return unittest.TestSuite(unittest.FunctionTestCase(test) for test in (
        test_missing_stock_installation_returns_no_candidate,
        test_stock_local_engine_returns_single_digit_candidate,
        test_stock_local_engine_respects_known_inverse_polarity,
        test_bounded_cli_rejects_multiple_words_or_malformed_output,
        test_timeout_and_oversized_cli_output_fail_closed,
    ))
