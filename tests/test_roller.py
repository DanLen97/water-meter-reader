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
                                      confidence=95, raw_candidate=7)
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
    assert result == RollerEvidence(None, "low_confidence", 89.9, 7)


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


def test_auto_polarity_both_known_contrast_shapes_and_uncertain_background():
    from PIL import ImageOps
    from reader.roller import recognize_roller_auto

    for image, expected in ((settled(), "dark_on_light"),
                            (ImageOps.invert(settled()), "light_on_dark")):
        result, polarity = recognize_roller_auto(image, Engine(), RollerPolicy(),
                                                alignment_valid=True)
        assert polarity == expected
        assert result.candidate == 7
    engine = Engine()
    mixed = Image.new("RGB", (32, 48), "white")
    ImageDraw.Draw(mixed).rectangle((0, 0, 15, 47), fill="black")
    result, polarity = recognize_roller_auto(mixed, engine, RollerPolicy(),
                                            alignment_valid=True)
    assert polarity is None
    assert result.status == "polarity_ambiguous"
    assert result.candidate is None
    assert engine.calls == 0


def test_diagnostic_raw_does_not_promote_quality_rejected_candidate():
    # A thin but high-contrast stroke falls below the geometry ink-area gate.
    image=Image.new("RGB",(32,48),"white")
    ImageDraw.Draw(image).line([(12,10),(12,36)],fill="black",width=3)
    # A plausible bounded interior shape that fails width. Explicitly diagnostic
    # only; unlike a clipped partial roll it may provide raw OCR evidence.
    result=recognize_roller(image,"dark_on_light",Engine(DigitReading("1",99)),
                            RollerPolicy(),alignment_valid=True,diagnostic_raw=True)
    assert result.candidate is None
    assert result.status=="image_quality"
    assert result.raw_candidate==1
    assert result.confidence==99
    engine=Engine(DigitReading("1",99))
    strict=recognize_roller(image,"dark_on_light",engine,RollerPolicy(),alignment_valid=True)
    assert strict.candidate is None
    assert strict.raw_candidate is None
    assert engine.calls==0


def test_thin_legible_stroke_only_explicit_diagnostic_uses_robust_contrast():
    image=Image.new("RGB",(32,48),"white")
    draw=ImageDraw.Draw(image)
    draw.line([(11,13),(16,10),(16,34)],fill="black",width=3)
    draw.line([(10,35),(22,35)],fill="black",width=3)
    engine=Engine(DigitReading("1",95))
    strict=recognize_roller(image,"dark_on_light",engine,RollerPolicy(),
                            alignment_valid=True)
    assert strict.candidate is None
    assert strict.status=="image_quality"
    assert engine.calls==0
    diagnostic=recognize_roller(image,"dark_on_light",engine,RollerPolicy(),
                                alignment_valid=True,diagnostic_raw=True)
    assert diagnostic.candidate==1
    assert diagnostic.raw_candidate==1
    assert engine.calls==1

def load_tests(loader, tests, pattern):
    """Include the pure functions in the project's unittest discovery."""
    import unittest
    return unittest.TestSuite(unittest.FunctionTestCase(test) for test in (
        test_settled_candidate_is_not_accepted_reading,
        test_partial_roll_abstains_even_if_engine_would_return_nine,
        test_bad_alignment_cannot_be_repaired_by_ocr,
        test_raw_confidence_is_not_calibrated_probability,
        test_unreadable_or_untrusted_engine_values_abstain,
        test_blank_and_occluded_regions_fail_quality_gate,
        test_bad_crop_dimensions_and_unconfirmed_polarity_fail_closed,
        test_auto_polarity_both_known_contrast_shapes_and_uncertain_background,
        test_diagnostic_raw_does_not_promote_quality_rejected_candidate,
        test_thin_legible_stroke_only_explicit_diagnostic_uses_robust_contrast,
    ))
