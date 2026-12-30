"""Optional pinned model adapter, no model files downloaded by tests."""
import os
from pathlib import Path
import tempfile
import unittest
from PIL import Image,ImageDraw

from reader.onnx_wheel_phase import OnnxWheelPhaseEngine
from reader.wheel_phase import PhasePolicy,recognize_wheel_phase


def crop():
    cell=Image.new("RGB",(32,48),"white")
    ImageDraw.Draw(cell).line([(7,11),(24,11),(13,36)],fill="black",width=5)
    context=Image.new("RGB",(64,48),"white")
    context.paste(cell,(16,0))
    return cell,context


def test_missing_or_unpinned_model_fails_closed_without_fetch():
    cell,context=crop()
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)/"wheels-v2.onnx"
        engine=OnnxWheelPhaseEngine(path)
        result=recognize_wheel_phase(cell,context,engine,PhasePolicy(),alignment_valid=True)
        assert result.reason=="phase_engine_unavailable"
        assert result.candidate is None and not path.exists()
        path.write_bytes(b"not the permitted model")
        result=recognize_wheel_phase(cell,context,engine,PhasePolicy(),alignment_valid=True)
        assert result.reason=="phase_engine_unavailable"
        assert result.candidate is None


def test_optional_exact_models_return_finite_under_normalized_phase_evidence():
    import math
    directory=os.environ.get("WMR_WHEEL_TEST_MODEL_DIR")
    if not directory:
        raise unittest.SkipTest("No explicit local model fixture directory")
    cell,context=crop()
    for version in (2,3):
        path=Path(directory).resolve()/f"wheels-v{version}.onnx"
        if not path.is_file():
            raise unittest.SkipTest("Exact model fixture not installed")
        engine=OnnxWheelPhaseEngine(path,version=version)
        log_mass=engine.infer(cell,context)
        assert len(log_mass)==100
        assert all(math.isfinite(x) and x<=0 for x in log_mass)
        total=sum(math.exp(x) for x in log_mass)
        assert 0<total<=1.001
        evidence=recognize_wheel_phase(cell,context,engine,PhasePolicy(),alignment_valid=True)
        assert evidence.masses is not None
        assert abs(evidence.missing_mass-max(0,1-total))<1e-6
        # The fixture has no physical target guarantee; never force an answer.
        assert evidence.status in ("settled_candidate","uncertain","transition_candidate")


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(unittest.FunctionTestCase(test) for test in (
        test_missing_or_unpinned_model_fails_closed_without_fetch,
        test_optional_exact_models_return_finite_under_normalized_phase_evidence,
    ))
