"""Public decimal string ↔ exact millilitre storage boundary (no floats)."""
import re

MAX_VOLUME_ML = 9_223_372_036_854_775_807
ML_PER_M3 = 1_000_000


def parse_m3(value: str | None) -> int | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 32 or not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,6})?", value):
        raise ValueError("Baseline must be a non-negative decimal string with at most six fractional digits")
    whole, _, fraction = value.partition(".")
    volume = int(whole) * ML_PER_M3 + int(fraction.ljust(6, "0"))
    if volume > MAX_VOLUME_ML:
        raise ValueError("Baseline exceeds the supported volume range")
    return volume
