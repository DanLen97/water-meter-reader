"""Explicit reviewed local operational policies; model integrity alone is not qualification.

The registry contains public immutable package identities and policy versions,
not model weights, paths, private training samples or an HTTP/user override.
"""
from dataclasses import dataclass,asdict
import json
from types import MappingProxyType

from .model_package import WindowModelSpec
from .region_crop import confirmed_geometry
from .calibration import CalibrationError


@dataclass(frozen=True)
class OperationalIdentity:
    policy_id: str
    model_id: str
    model_sha256: str
    manifest_sha256: str
    clock_policy: str

    @property
    def serialized(self):
        """Canonical durable metadata for exact equality, never backfilled."""
        return json.dumps(asdict(self),sort_keys=True,separators=(",",":"))


V2_OPERATIONAL_POLICY=OperationalIdentity(
    "own-window-rollover-v2-static-burst-v1",
    "own-window-rollover-v2",
    "af8c918e52da30baacab581cbf9ddce33ff08ed02e34c9469879127f5c8cb6ef",
    "54c5160fc161d955096e4ae972bcd32832160bfc3a92ba0708e269f670dda970",
    "local-clock-continuity-v1",
)
V2_CONTEXT_POLICY=OperationalIdentity(
    "own-window-rollover-v2-static-burst-physics-context-v1",
    V2_OPERATIONAL_POLICY.model_id,V2_OPERATIONAL_POLICY.model_sha256,
    V2_OPERATIONAL_POLICY.manifest_sha256,V2_OPERATIONAL_POLICY.clock_policy,
)

V2_LAST_CENTER_POLICY=OperationalIdentity(
    "own-window-rollover-v2-static-burst-last-center-absent-v1",
    V2_OPERATIONAL_POLICY.model_id,V2_OPERATIONAL_POLICY.model_sha256,
    V2_OPERATIONAL_POLICY.manifest_sha256,V2_OPERATIONAL_POLICY.clock_policy,
)


V2_ROLLER_POLICY=OperationalIdentity(
    "own-window-rollover-v2-static-burst-roller-corroboration-v1",
    V2_OPERATIONAL_POLICY.model_id,V2_OPERATIONAL_POLICY.model_sha256,
    V2_OPERATIONAL_POLICY.manifest_sha256,V2_OPERATIONAL_POLICY.clock_policy,
)


V2_BOOTSTRAP_POLICY=OperationalIdentity(
    "own-window-rollover-v2-static-burst-manual-bootstrap-v1",V2_OPERATIONAL_POLICY.model_id,
    V2_OPERATIONAL_POLICY.model_sha256,V2_OPERATIONAL_POLICY.manifest_sha256,V2_OPERATIONAL_POLICY.clock_policy)

V2_OPERATIONAL_SPEC=WindowModelSpec(V2_OPERATIONAL_POLICY.model_id,852044,V2_OPERATIONAL_POLICY.model_sha256,
                                    V2_OPERATIONAL_POLICY.manifest_sha256)
OPERATIONAL_POLICIES=MappingProxyType({V2_OPERATIONAL_SPEC:V2_OPERATIONAL_POLICY})


def approved_operational_identity(spec):
    """Only a loader-verified exact spec may select a reviewed policy."""
    try:return OPERATIONAL_POLICIES.get(spec) if type(spec) is WindowModelSpec else None
    except TypeError:return None


def operational_layout_supported(configuration):
    """Eight confirmed rollers in physical left-to-right descending order.

    This is a deliberately narrow first policy. Other layouts and dials stay
    diagnostic-only. It does not infer a missing digit, carry or wrap.
    """
    try:
        if (not isinstance(configuration,dict) or not isinstance(configuration.get("digits"),list)
                or len(configuration["digits"])!=8 or configuration.get("dials")!=[]):
            return False
        _,geometry=confirmed_geometry(configuration)
        digits=geometry["digits"]
        return all(a["exponent"]-b["exponent"]==1 and a["rect"]["x"]<b["rect"]["x"]
                   and a["rect"]["x"]+a["rect"]["width"]<=b["rect"]["x"] for a,b in zip(digits,digits[1:]))
    except (CalibrationError,KeyError,TypeError,ValueError,OverflowError):
        return False
