"""Pure calibration coordinate contract, independent of capture/recognition.

Reference dimensions are decoded EXIF-upright pixels. Persistent regions use
integer millionths of the expanded upright pixel-edge canvas. Angles are
positive clockwise; image y increases downward.
"""
from dataclasses import dataclass
import math
import re

from .images import MAX_IMAGE_DIMENSION, MAX_IMAGE_PIXELS
from .volume import MAX_VOLUME_ML, ML_PER_M3, parse_m3

NORMALIZED = 1_000_000
MAX_DIGITS = 19
MAX_DIALS = 4
MIN_EXPONENT = -6
MAX_EXPONENT = 12


class CalibrationError(ValueError):
    """Invalid or incomplete calibration (safe caller-facing detail)."""


def _object(value, keys, label):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise CalibrationError(f"Invalid {label} fields")
    return value


def _integer(value, low, high, label):
    if type(value) is not int or not low <= value <= high:
        raise CalibrationError(f"{label} must be an integer from {low} to {high}")
    return value


def validate_orientation(value):
    item = _object(value, ("quarter_turns", "fine_millidegrees"), "orientation")
    return {
        "quarter_turns": _integer(item["quarter_turns"], 0, 3, "Quarter turns"),
        "fine_millidegrees": _integer(item["fine_millidegrees"], -45000, 45000, "Fine angle"),
    }


@dataclass(frozen=True)
class OrientationFrame:
    raw_width: int
    raw_height: int
    width: int
    height: int
    cosine: float
    sine: float

    def to_upright(self, x, y):
        dx, dy = x - self.raw_width / 2, y - self.raw_height / 2
        return (
            dx * self.cosine - dy * self.sine + self.width / 2,
            dx * self.sine + dy * self.cosine + self.height / 2,
        )

    def to_raw(self, x, y):
        dx, dy = x - self.width / 2, y - self.height / 2
        return (
            dx * self.cosine + dy * self.sine + self.raw_width / 2,
            -dx * self.sine + dy * self.cosine + self.raw_height / 2,
        )


def orientation_frame(dimensions, orientation) -> OrientationFrame:
    dimensions = _object(dimensions, ("width", "height"), "reference dimensions")
    width = _integer(dimensions["width"], 1, MAX_IMAGE_DIMENSION, "Reference width")
    height = _integer(dimensions["height"], 1, MAX_IMAGE_DIMENSION, "Reference height")
    if width * height > MAX_IMAGE_PIXELS:
        raise CalibrationError("Reference exceeds the decoded pixel limit")
    orientation = validate_orientation(orientation)
    quarter = orientation["quarter_turns"]
    fine = orientation["fine_millidegrees"]
    if fine == 0:
        cosine, sine = ((1, 0), (0, 1), (-1, 0), (0, -1))[quarter]
    else:
        angle = math.radians(quarter * 90 + fine / 1000)
        cosine, sine = math.cos(angle), math.sin(angle)
    # Prevent a last-bit trig error at an integer edge from expanding the
    # canvas by a spurious pixel. Matches the browser's shared convention.
    canvas_w = math.ceil(abs(width * cosine) + abs(height * sine) - 1e-10)
    canvas_h = math.ceil(abs(width * sine) + abs(height * cosine) - 1e-10)
    return OrientationFrame(width, height, canvas_w, canvas_h, cosine, sine)


def _point(value, label):
    point = _object(value, ("x", "y"), label)
    return {name: _integer(point[name], 0, NORMALIZED, f"{label} {name}") for name in ("x", "y")}


def _rect(value, frame):
    rect = _object(value, ("x", "y", "width", "height"), "region rectangle")
    result = {
        "x": _integer(rect["x"], 0, NORMALIZED, "Region x"),
        "y": _integer(rect["y"], 0, NORMALIZED, "Region y"),
        "width": _integer(rect["width"], 1, NORMALIZED, "Region width"),
        "height": _integer(rect["height"], 1, NORMALIZED, "Region height"),
    }
    if result["x"] + result["width"] > NORMALIZED or result["y"] + result["height"] > NORMALIZED:
        raise CalibrationError("Region rectangle must remain inside the upright image")
    if (result["width"] * frame.width < NORMALIZED
            or result["height"] * frame.height < NORMALIZED):
        raise CalibrationError("Region rectangle must cover at least one pixel in each dimension")
    return result


def validate_static_anchors(value, frame):
    """Optional inclusion rectangles; actual static pixels are sampled after
    subtracting changing regions and source padding. Empty = legacy behavior."""
    if not isinstance(value,list) or len(value)>4:
        raise CalibrationError("There may be up to four static alignment anchors")
    result=[_rect(rect,frame) for rect in value]
    if any(rect in result[:i] for i,rect in enumerate(result)):
        raise CalibrationError("Static alignment anchors must be unique")
    return result


def _region(value, frame, *, dial=False):
    keys = ("id", "rect", "exponent", "center", "zero", "direction") if dial else ("id", "rect", "exponent")
    item = _object(value, keys, "dial region" if dial else "digit region")
    if not isinstance(item["id"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", item["id"]):
        raise CalibrationError("Region ID must be a bounded opaque identifier")
    result = {
        "id": item["id"],
        "rect": _rect(item["rect"], frame),
        "exponent": _integer(item["exponent"], MIN_EXPONENT, MAX_EXPONENT, "Volume exponent"),
    }
    if dial:
        center, zero = _point(item["center"], "Dial center"), _point(item["zero"], "Dial zero")
        rect = result["rect"]
        if not (rect["x"] < center["x"] < rect["x"] + rect["width"]
                and rect["y"] < center["y"] < rect["y"] + rect["height"]):
            raise CalibrationError("Dial center must lie strictly inside its rectangle")
        if not (rect["x"] <= zero["x"] <= rect["x"] + rect["width"]
                and rect["y"] <= zero["y"] <= rect["y"] + rect["height"]):
            raise CalibrationError("Dial zero must lie inside its rectangle")
        dx = (zero["x"] - center["x"]) * frame.width
        dy = (zero["y"] - center["y"]) * frame.height
        if dx * dx + dy * dy < NORMALIZED * NORMALIZED:
            raise CalibrationError("Dial zero must be at least one pixel from its center")
        if item["direction"] not in ("cw", "ccw"):
            raise CalibrationError("Dial direction must be cw or ccw")
        result.update(center=center, zero=zero, direction=item["direction"])
    return result


def _overlap(first, second):
    return (min(first["x"] + first["width"], second["x"] + second["width"])
            > max(first["x"], second["x"])
            and min(first["y"] + first["height"], second["y"] + second["height"])
            > max(first["y"], second["y"]))


def validate_geometry(digits, dials, frame, *, complete=False):
    if not isinstance(digits, list) or len(digits) > MAX_DIGITS:
        raise CalibrationError("There may be up to 19 digit regions")
    if not isinstance(dials, list) or len(dials) > MAX_DIALS:
        raise CalibrationError("There may be up to four dial regions")
    result = {"digits": [_region(item, frame) for item in digits],
              "dials": [_region(item, frame, dial=True) for item in dials]}
    regions = result["digits"] + result["dials"]
    ids = [region["id"] for region in regions]
    exponents = [region["exponent"] for region in regions]
    if len(set(ids)) != len(ids):
        raise CalibrationError("Region IDs must be unique")
    if len(set(exponents)) != len(exponents):
        raise CalibrationError("Numeric significance must not be assigned twice")
    if complete:
        if not result["digits"]:
            raise CalibrationError("At least one digit region is required")
        # Confirmed region order is explicit: high-to-low roller places,
        # followed by any optional lower-significance analog dial places.
        if any(a - b != 1 for a, b in zip(exponents, exponents[1:])):
            raise CalibrationError("Confirmed numeric places must be contiguous and in descending order")
        if sum(9 * 10 ** (exponent + 6) for exponent in exponents) > MAX_VOLUME_ML:
            raise CalibrationError("Configured display range exceeds exact volume storage")
        if any(_overlap(a["rect"], b["rect"]) for i, a in enumerate(regions) for b in regions[i+1:]):
            raise CalibrationError("Confirmed digit and dial rectangles must not overlap")
        # Expanded rotation canvas contains padding without source pixels.
        # Allow only the actual integer-millionth edge quantization error.
        tolerance = 2 * max(frame.width, frame.height) / NORMALIZED + 1e-8
        for region in regions:
            points = list(_corners(region["rect"]))
            if "center" in region:
                points.extend((region["center"], region["zero"]))
            for point in points:
                x, y = frame.to_raw(*_pixel_point(point, frame))
                if not (-tolerance <= x <= frame.raw_width+tolerance
                        and -tolerance <= y <= frame.raw_height+tolerance):
                    raise CalibrationError("Confirmed regions must lie inside the rotated source image; adjust regions in padding")
    return result


def confirmed_display_bounds_ml(geometry, frame):
    validated = validate_geometry(geometry["digits"], geometry["dials"], frame, complete=True)
    regions = validated["digits"] + validated["dials"]
    resolution = 10 ** (regions[-1]["exponent"] + 6)
    maximum = sum(9 * 10 ** (region["exponent"] + 6) for region in regions)
    return resolution, maximum


def confirmed_resolution_ml(geometry, frame):
    return confirmed_display_bounds_ml(geometry, frame)[0]


BASELINE_ERRORS = {
    "baseline_missing": "Enter a manual baseline before confirming it",
    "baseline_resolution": "Manual baseline must match the configured display resolution",
    "baseline_range": "Manual baseline exceeds the configured display range",
}


def baseline_problem(geometry, frame, baseline_ml):
    resolution, maximum = confirmed_display_bounds_ml(geometry, frame)
    if baseline_ml is None:
        return "baseline_missing"
    if baseline_ml > maximum:
        return "baseline_range"
    if baseline_ml % resolution:
        return "baseline_resolution"
    return None


def require_compatible_baseline(geometry, frame, baseline_ml):
    problem = baseline_problem(geometry, frame, baseline_ml)
    if problem is not None:
        raise CalibrationError(BASELINE_ERRORS[problem])


def _round_coordinate(value):
    # JavaScript Math.round: half ties toward positive infinity.
    return math.floor(value + .5)


def _pixel_point(point, frame):
    return point["x"] * frame.width / NORMALIZED, point["y"] * frame.height / NORMALIZED


def _normalize_point(point, frame):
    return {"x": _round_coordinate(point[0] / frame.width * NORMALIZED),
            "y": _round_coordinate(point[1] / frame.height * NORMALIZED)}


def _corners(rect):
    left, top = rect["x"], rect["y"]
    right, bottom = left + rect["width"], top + rect["height"]
    return ({"x":left,"y":top}, {"x":right,"y":top}, {"x":right,"y":bottom}, {"x":left,"y":bottom})


def _check_projected_point(point, frame):
    # Tolerate only floating-point roundoff, never clip a real region.
    x, y = point
    if not (-1e-8 <= x <= frame.width + 1e-8 and -1e-8 <= y <= frame.height + 1e-8):
        raise CalibrationError("A projected region leaves the upright image; adjust or remove it first")
    return point


def _rebox(points, frame):
    left = _round_coordinate(min(x for x, _ in points) / frame.width * NORMALIZED)
    top = _round_coordinate(min(y for _, y in points) / frame.height * NORMALIZED)
    right = _round_coordinate(max(x for x, _ in points) / frame.width * NORMALIZED)
    bottom = _round_coordinate(max(y for _, y in points) / frame.height * NORMALIZED)
    return {"x":left, "y":top, "width":right-left, "height":bottom-top}


def _raw_point(point, frame):
    return list(frame.to_raw(*_pixel_point(point, frame)))


def _validated_anchor(value, *, dial=False):
    """Validate server-owned persisted anchor data before projecting it."""
    expected = ("corners", "center", "zero") if dial else ("corners",)
    anchor = _object(value, expected, "geometry anchor")

    def raw_point(point):
        if (not isinstance(point, (list, tuple)) or len(point) != 2
                or any(type(v) not in (int, float) or not math.isfinite(v)
                       or abs(v) > MAX_IMAGE_DIMENSION * 4 for v in point)):
            raise CalibrationError("Invalid persisted geometry anchor")
        return list(point)

    corners = anchor["corners"]
    if not isinstance(corners, list) or len(corners) != 4:
        raise CalibrationError("Invalid persisted rectangle anchor")
    result = {"corners":[raw_point(point) for point in corners]}
    if dial:
        result.update(center=raw_point(anchor["center"]), zero=raw_point(anchor["zero"]))
    return result


def geometry_anchors(geometry, frame, *, previous_geometry=None, previous_anchors=None):
    """Build raw pixel-space anchors, preserving those of unedited fields.

    Only server-owned anchors are persisted; clients submit normalized
    rectangles and points, never internal raw quadrilateral coordinates.
    """
    geometry = _object(geometry, ("digits", "dials"), "geometry")
    current = validate_geometry(geometry["digits"], geometry["dials"], frame)
    previous = {"digits": [], "dials": []}
    if previous_geometry is not None:
        previous = validate_geometry(previous_geometry["digits"], previous_geometry["dials"], frame)
    previous_anchors = previous_anchors if previous_anchors is not None else {}
    result = {}
    for kind in ("digits", "dials"):
        old_regions = {region["id"]:region for region in previous[kind]}
        for region in current[kind]:
            identity = region["id"]
            old = old_regions.get(identity)
            anchor = _validated_anchor(previous_anchors[identity], dial=kind == "dials") if (
                old is not None and identity in previous_anchors) else None
            raw = {"corners": (anchor["corners"] if anchor is not None and old["rect"] == region["rect"]
                               else [_raw_point(point, frame) for point in _corners(region["rect"])])}
            if kind == "dials":
                for key in ("center", "zero"):
                    raw[key] = (anchor[key] if anchor is not None and old[key] == region[key]
                                else _raw_point(region[key], frame))
            result[identity] = raw
    return result


def project_anchored_geometry(geometry, anchors, previous_frame, next_frame):
    """Project immutable raw anchors and rebox the tentative upright rectangles."""
    if ((previous_frame.raw_width, previous_frame.raw_height)
            != (next_frame.raw_width, next_frame.raw_height)):
        raise CalibrationError("Cannot reproject geometry between different references")
    old = validate_geometry(geometry["digits"], geometry["dials"], previous_frame)
    projected = {"digits": [], "dials": []}
    if set(anchors) != {item["id"] for kind in ("digits", "dials") for item in old[kind]}:
        raise CalibrationError("Geometry anchors do not match regions")
    for kind in ("digits", "dials"):
        for region in old[kind]:
            anchor = _validated_anchor(anchors[region["id"]], dial=kind == "dials")
            corners = [_check_projected_point(next_frame.to_upright(*point), next_frame)
                       for point in anchor["corners"]]
            mapped = {**region, "rect": _rebox(corners, next_frame)}
            if kind == "dials":
                for key in ("center", "zero"):
                    mapped[key] = _normalize_point(
                        _check_projected_point(next_frame.to_upright(*anchor[key]), next_frame), next_frame)
            projected[kind].append(mapped)
    return validate_geometry(projected["digits"], projected["dials"], next_frame)


def reproject_geometry(digits, dials, previous_frame, next_frame):
    """One-off reproject of user-edited geometry; use anchors for repeat edits."""
    geometry = {"digits": digits, "dials": dials}
    return project_anchored_geometry(geometry, geometry_anchors(geometry, previous_frame),
                                     previous_frame, next_frame)

DEFAULT_OPERATION = {
    "interval_seconds": 300,
    "max_rate_m3_per_hour": None,
    "frames_per_attempt": 2,
    "retry_count": 1,
    "ha_included": False,
    "baseline_m3": None,
    "enabled": False,
    "rollover_capacity_m3": None,
}


def format_m3(value):
    if value is None:
        return None
    whole, fraction = divmod(value, ML_PER_M3)
    return f"{whole}.{fraction:06d}".rstrip("0").rstrip(".")


def validate_operation(value, *, complete=False, previous=None):
    extensions = {"enabled", "rollover_capacity_m3"}
    required = DEFAULT_OPERATION.keys() - extensions
    if not isinstance(value,dict) or not required <= value.keys() or value.keys() - DEFAULT_OPERATION.keys():
        raise CalibrationError("Invalid operation fields")
    item = {**DEFAULT_OPERATION, **(previous or {}), **value}
    if type(item["enabled"]) is not bool:
        raise CalibrationError("Acquisition enabled must be a boolean")
    try:
        capacity = parse_m3(item["rollover_capacity_m3"])
    except ValueError:
        raise CalibrationError("Rollover capacity must be an exact positive m³ decimal string") from None
    if capacity == 0:
        raise CalibrationError("Rollover capacity must be positive")
    if type(item["ha_included"]) is not bool:
        raise CalibrationError("HA inclusion must be a boolean")
    try:
        baseline = parse_m3(item["baseline_m3"])
    except ValueError:
        raise CalibrationError("Baseline must be an exact nonnegative m³ decimal string") from None
    try:
        rate = parse_m3(item["max_rate_m3_per_hour"])
    except ValueError:
        raise CalibrationError("Maximum rate must be an exact positive m³/h decimal string") from None
    if rate == 0:
        raise CalibrationError("Maximum rate must be positive")
    if complete and (baseline is None or rate is None):
        raise CalibrationError("Enter the initial manual baseline and maximum rate")
    return {
        "interval_seconds": _integer(item["interval_seconds"], 30, 86400, "Interval seconds"),
        "max_rate_m3_per_hour": format_m3(rate),
        "frames_per_attempt": _integer(item["frames_per_attempt"], 2, 10, "Frames per attempt"),
        "retry_count": _integer(item["retry_count"], 0, 5, "Retry count"),
        "ha_included": item["ha_included"],
        "baseline_m3": format_m3(baseline),
        "enabled": item["enabled"],
        "rollover_capacity_m3": format_m3(capacity),
    }

def validate_rollover_capacity(geometry, frame, capacity_m3):
    """Explicit capacity must equal the exact full decimal display cycle."""
    capacity = parse_m3(capacity_m3)
    if capacity is None:
        return
    validated = validate_geometry(geometry["digits"], geometry["dials"], frame, complete=True)
    weights = [10 ** (region["exponent"]+6) for region in validated["digits"]+validated["dials"]]
    expected = 9*sum(weights)+min(weights)
    if expected > MAX_VOLUME_ML or expected != capacity:
        raise CalibrationError("Rollover capacity must equal the configured display wrap boundary")
