"""Versioned per-meter portability, independent of instance identifiers."""
from dataclasses import dataclass, field
import base64
import hashlib
import json
from .calibration import (CalibrationError, validate_orientation, orientation_frame,
    validate_geometry, validate_operation, validate_rollover_capacity, require_compatible_baseline,validate_static_anchors)
from .vision import require_static_anchor_coverage
from .images import decode_reference_base64, VerifiedJpeg
from .volume import parse_m3
from .camera import credentials_from

PORTABLE_FIELDS = {"schema", "name", "camera", "reference_jpeg_base64", "orientation", "digits", "dials", "operation"}
PORTABLE_OPTIONAL_FIELDS={"static_anchors"}
OPERATION_FIELDS = {"interval_seconds", "frames_per_attempt", "retry_count", "max_rate_m3_per_hour", "baseline_m3", "rollover_capacity_m3"}


def _object(obj, fields):
    if not isinstance(obj, dict) or obj.keys() != fields:
        raise CalibrationError("Invalid portable configuration fields")
    return obj


def _regions(items, *, dial=False):
    if not isinstance(items,list) or len(items) > (4 if dial else 19):
        raise CalibrationError("Invalid portable regions")
    fields={"rect","exponent"} | ({"center","zero","direction"} if dial else set())
    return [{**_object(item,fields),"id":f"{'dial' if dial else 'digit'}-{index}"}
            for index,item in enumerate(items)]


@dataclass(frozen=True)
class PortableSetup:
    name: str
    camera: dict
    image: VerifiedJpeg
    orientation: dict
    geometry: dict
    operation: dict
    static_anchors: list=field(default_factory=list)

    def document(self, *, reference_digest=False):
        return {"schema":1,"name":self.name,"camera":self.camera,
                "reference_jpeg_base64":self.image.digest if reference_digest else base64.b64encode(self.image.data).decode("ascii"),
                "orientation":self.orientation,
                **({"static_anchors":self.static_anchors} if self.static_anchors else {}),
                **{kind:[{k:v for k,v in item.items() if k!="id"} for item in self.geometry[kind]]
                   for kind in ("digits","dials")},
                "operation":{k:v for k,v in self.operation.items() if k in OPERATION_FIELDS}}

    def review(self, conflicts):
        # Bind the normalized document (including exact image digest), and
        # current conflict counts. Local credentials are entered only on commit.
        fields=self.document(reference_digest=True)
        token=hashlib.sha256(json.dumps([fields,conflicts],sort_keys=True,separators=(",",":"),
                                        ensure_ascii=True,allow_nan=False).encode()).hexdigest()
        return {"review_token":token,"name":self.name,"camera":self.camera,
                "image":{"width":self.image.width,"height":self.image.height},
                "digits":len(self.geometry["digits"]),"dials":len(self.geometry["dials"]),
                "baseline_m3":self.operation["baseline_m3"],"conflicts":conflicts}


def validate_portable(data, normalize_name, policy):
    if not isinstance(data,dict) or not PORTABLE_FIELDS<=data.keys() or data.keys()-PORTABLE_FIELDS-PORTABLE_OPTIONAL_FIELDS:
        raise CalibrationError("Invalid portable configuration fields")
    if type(data["schema"]) is not int or data["schema"] != 1:
        raise CalibrationError("Unsupported portable configuration version")
    name=normalize_name(data["name"])
    camera=_object(data["camera"],{"name","url","requires_credentials"})
    if type(camera["requires_credentials"]) is not bool:
        raise CalibrationError("Invalid camera authentication indicator")
    camera={"name":normalize_name(camera["name"]),"url":policy.normalize_url(camera["url"]),
            "requires_credentials":camera["requires_credentials"]}
    image=decode_reference_base64(data["reference_jpeg_base64"])
    orientation=validate_orientation(data["orientation"])
    frame=orientation_frame({"width":image.width,"height":image.height},orientation)
    geometry=validate_geometry(_regions(data["digits"]),_regions(data["dials"],dial=True),frame,complete=True)
    op=_object(data["operation"],OPERATION_FIELDS)
    operation=validate_operation({**op,"enabled":False,"ha_included":False},complete=True)
    validate_rollover_capacity(geometry,frame,operation["rollover_capacity_m3"])
    require_compatible_baseline(geometry,frame,parse_m3(operation["baseline_m3"]))
    anchors=validate_static_anchors(data.get("static_anchors",[]),frame)
    require_static_anchor_coverage(image,orientation,geometry,anchors)
    return PortableSetup(name,camera,image,orientation,geometry,operation,anchors)


def validate_local_credentials(setup, value):
    if not setup.camera["requires_credentials"]:
        if value is not None: raise CalibrationError("Unexpected camera credentials")
        return {"username":None,"password":None}
    _object(value,{"username","password"})
    creds=credentials_from(value)
    if creds["username"] is None or creds["password"] is None:
        raise CalibrationError("Re-enter camera credentials locally")
    return creds
