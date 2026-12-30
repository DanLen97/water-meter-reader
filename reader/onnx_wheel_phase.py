"""Optional local official VisionState ONNX adapter; no runtime model fetch."""
from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import threading
from PIL import Image,ImageOps

from .wheel_phase import PhaseEngineUnavailable

MODEL_REVISION="3790010fabe91a100deb6a31b2aa34fb22fa6457"
MODEL_SIZE=6_102_872
MODEL_SHA256={
    2:"5644705e1f0e684b30bf3c7a6cb23e7eb1ddda616cd16b5321423f45bf7fd8b6",
    3:"2f992ef69f80b2bc14d268ad24ffc57ab12628af35c09361ce21b76060cfc663",
}


@dataclass
class OnnxWheelPhaseEngine:
    """Trusted local installation path, fixed v2/v3 model identity, CPU only.

    Dependency import and model initialization are lazy and fail closed.
    Caller must own global scheduling and bounded whole-attempt execution;
    this adapter has one nonblocking lock and one fixed-size inference.
    """
    model_path: Path
    version: int = 2
    _session: object | None=field(default=None,init=False,repr=False)
    _lock: threading.Lock=field(default_factory=threading.Lock,init=False,repr=False)

    def __post_init__(self):
        if type(self.version) is not int or self.version not in MODEL_SHA256:
            raise ValueError("Only pinned wheel model v2/v3 supported")

    def _initialize(self,ort):
        if self._session is not None:
            return self._session
        try:
            if not self.model_path.is_absolute() or not self.model_path.is_file():
                raise PhaseEngineUnavailable("Pinned wheel model missing")
            # Verify the exact bytes that are loaded. Bounded and no symlink/
            # replacement race between validation and native model creation.
            with self.model_path.open("rb") as stream:
                raw=stream.read(MODEL_SIZE+1)
            if len(raw)!=MODEL_SIZE or hashlib.sha256(raw).hexdigest()!=MODEL_SHA256[self.version]:
                raise PhaseEngineUnavailable("Unpinned wheel model")
            options=ort.SessionOptions()
            options.intra_op_num_threads=1
            options.inter_op_num_threads=1
            options.log_severity_level=3
            session=ort.InferenceSession(raw,sess_options=options,providers=["CPUExecutionProvider"])
            inputs={item.name:tuple(item.shape[1:]) for item in session.get_inputs()}
            outputs={item.name:tuple(item.shape[1:]) for item in session.get_outputs()}
            if inputs!={"cells":(1,48,32),"context":(1,48,64)} or outputs!={"logits":(100,),"embedding":(512,)}:
                raise PhaseEngineUnavailable("Unexpected pinned model contract")
            self._session=session
            return session
        except PhaseEngineUnavailable:
            raise
        except Exception:
            # Do not expose paths/native parser errors to camera/user clients.
            raise PhaseEngineUnavailable("Local wheel model unavailable") from None

    @staticmethod
    def _prepare(image,size,np):
        # Official model card: minimum RGB channel, resize bilinear,
        # autocontrast 1% cutoff, float0..1. No forced digit or crop trimming.
        gray=Image.fromarray(np.asarray(image,dtype=np.uint8).min(axis=2),"L")
        gray=ImageOps.autocontrast(gray.resize(size,Image.Resampling.BILINEAR),cutoff=1)
        return np.asarray(gray,dtype=np.float32)[None,None,:,:]/255

    def infer(self,cell:Image.Image,context:Image.Image)->tuple[float,...]:
        if (cell.mode!="RGB" or context.mode!="RGB" or not 24<=cell.width<=512
                or not 32<=cell.height<=512 or context.size!=(cell.width*2,cell.height)):
            raise PhaseEngineUnavailable("Invalid wheel model input")
        if not self._lock.acquire(blocking=False):
            raise PhaseEngineUnavailable("Wheel model busy")
        try:
            try:
                import numpy as np
                import onnxruntime as ort
            except ImportError:
                raise PhaseEngineUnavailable("Optional local ONNX runtime unavailable") from None
            session=self._initialize(ort)
            try:
                logits=session.run(["logits"],{"cells":self._prepare(cell,(32,48),np),
                                               "context":self._prepare(context,(64,48),np)})[0]
                if logits.shape!=(1,100) or not np.isfinite(logits).all():
                    raise PhaseEngineUnavailable("Invalid wheel model optical evidence")
                return tuple(float(x) for x in logits[0])
            except PhaseEngineUnavailable:
                raise
            except Exception:
                raise PhaseEngineUnavailable("Local wheel inference failed") from None
        finally:
            self._lock.release()
