from PIL import Image, ImageDraw

from reader.roller import DigitReading, RollerEvidence, RollerPolicy, recognize_roller


class Engine:
    def __init__(self, value=DigitReading("7", 95)):
        self.value = value
        self.calls = 0

    def recognize(self, image):
        self.calls += 1
        return self.value


def settled():
    # A hand-drawn seven within a calibrated roller, independent of OCR output.
    image = Image.new("RGB", (32, 48), "white")
    draw = ImageDraw.Draw(image)
    draw.line([(7, 11), (24, 11), (13, 36)], fill="black", width=5)
    return image


def test_settled_candidate_is_not_accepted_reading():
    engine = Engine()
    evidence = recognize_roller(settled(), "dark_on_light", engine,
                                RollerPolicy(min_confidence=90), alignment_valid=True)
    assert evidence == RollerEvidence(candidate=7, status="settled_candidate",
                                      confidence=95)
    assert engine.calls == 1


def test_partial_roll_abstains_even_if_engine_would_return_nine():
    image = Image.new("RGB", (32, 48), "white")
    draw = ImageDraw.Draw(image)
    # Visible lower arc of 9 above upper arc of 0; both cross ROI boundary.
    draw.ellipse((6, -17, 26, 13), outline="black", width=5)
    draw.ellipse((6, 32, 26, 64), outline="black", width=5)
    engine = Engine(DigitReading("9", 100))
    evidence = recognize_roller(image, "dark_on_light", engine,
                                RollerPolicy(), alignment_valid=True)
    assert evidence == RollerEvidence(None, "partial_or_clipped")
    assert engine.calls == 0


def test_bad_alignment_cannot_be_repaired_by_ocr():
    engine = Engine()
    result = recognize_roller(settled(), "dark_on_light", engine, RollerPolicy(),
                              alignment_valid=False)
    assert result == RollerEvidence(None, "geometry_invalid")
    assert engine.calls == 0


def test_raw_confidence_is_not_calibrated_probability():
    engine = Engine(DigitReading("7", 89.9))
    result = recognize_roller(settled(), "dark_on_light", engine,
                              RollerPolicy(min_confidence=90), alignment_valid=True)
    assert result == RollerEvidence(None, "low_confidence", 89.9)


def test_unreadable_or_untrusted_engine_values_abstain():
    for value in (None, DigitReading("79", 99), DigitReading("O", 99),
                  DigitReading("7", float("nan")), DigitReading("7", True),
                  DigitReading("7", 101), DigitReading("7", -1)):
        result = recognize_roller(settled(), "dark_on_light", Engine(value),
                                  RollerPolicy(), alignment_valid=True)
        assert result.candidate is None
        assert result.status == "unreadable"


def test_blank_and_occluded_regions_fail_quality_gate():
    engine = Engine()
    blank = Image.new("RGB", (32, 48), "white")
    result = recognize_roller(blank, "dark_on_light", engine,
                              RollerPolicy(), alignment_valid=True)
    assert result == RollerEvidence(None, "image_quality")
    # Severe blockage over roller removes meaningful glyph geometry.
    black = Image.new("RGB", (32, 48), "black")
    result = recognize_roller(black, "dark_on_light", engine,
                              RollerPolicy(), alignment_valid=True)
    assert result == RollerEvidence(None, "image_quality")
    assert engine.calls == 0


def test_bad_crop_dimensions_and_unconfirmed_polarity_fail_closed():
    engine = Engine()
    for image, polarity in ((Image.new("RGB", (513, 400)), "dark_on_light"),
                            (Image.new("RGB", (32, 32)), "dark_on_light"),
                            (settled(), "auto")):
        result = recognize_roller(image, polarity, engine, RollerPolicy(),
                                  alignment_valid=True)
        assert result == RollerEvidence(None, "geometry_invalid")
    assert engine.calls == 0
