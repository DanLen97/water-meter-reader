"""Public calibrated region adapter; no assembled reading or persistence."""
from PIL import Image, ImageDraw

from reader.digit_calibration import recognize_calibrated_digits
from reader.roller import DigitReading, RollerPolicy
from reader.calibration import CalibrationError

CONFIG={
    "calibration_status":"confirmed","geometry_revision":4,"confirmed_geometry_revision":4,
    "reference":{"digest":"1"*64,"width":200,"height":120},
    "orientation":{"quarter_turns":0,"fine_millidegrees":0},
    "digits":[{"id":"ten","rect":{"x":100000,"y":200000,"width":160000,"height":400000},"exponent":1},
              {"id":"one","rect":{"x":500000,"y":200000,"width":160000,"height":400000},"exponent":0}],
    "dials":[],"resolution_ml":"1000000",
}


class Engine:
    def __init__(self):
        self.calls=0

    def recognize(self,image):
        self.calls+=1
        return DigitReading("0" if self.calls==1 else "7",95)


def generated_image():
    image=Image.new("RGB",(200,120),"white")
    d=ImageDraw.Draw(image)
    # First configured ROI white background black ink, second black/white.
    d.ellipse((26,34,44,61),outline="black",width=4)
    d.rectangle((100,24,131,71),fill="black")
    d.line([(107,35),(124,35),(113,60)],fill="white",width=5)
    return image


def test_confirmed_calibrated_digits_preserve_ids_significance_and_zero():
    engine=Engine()
    result=recognize_calibrated_digits(generated_image(),CONFIG,engine,RollerPolicy())
    assert result.resolution_ml==1_000_000
    assert result.contributions_ml==(0,7_000_000)
    assert [(r.region_id,r.exponent,r.candidate,r.polarity) for r in result.regions]==[
        ("ten",1,0,"dark_on_light"),("one",0,7,"light_on_dark")]


def test_unknown_adjacent_roll_is_not_filled_by_first_candidate():
    engine=Engine()
    image=generated_image()
    d=ImageDraw.Draw(image)
    d.rectangle((100,24,131,71),fill="black")
    d.ellipse((106,14,126,37),outline="white",width=4)
    d.ellipse((106,57,126,82),outline="white",width=4)
    result=recognize_calibrated_digits(image,CONFIG,engine,RollerPolicy())
    assert result.regions[0].candidate==0
    assert result.regions[1].candidate is None
    assert result.regions[1].contribution_ml is None
    assert result.contributions_ml is None
    assert engine.calls==1


def test_bad_alignment_never_calls_engine_or_fills_from_reference():
    engine=Engine()
    for aligned in (None,Image.new("RGB",(201,120))):
        result=recognize_calibrated_digits(aligned,CONFIG,engine,RollerPolicy())
        assert result.contributions_ml is None
        assert [r.region_id for r in result.regions]==["ten","one"]
        assert all(r.candidate is None for r in result.regions)
    assert engine.calls==0


def test_stale_geometry_never_calls_engine():
    engine=Engine()
    try:
        recognize_calibrated_digits(generated_image(),{**CONFIG,"geometry_revision":5},engine,RollerPolicy())
    except CalibrationError:
        pass
    else:
        raise AssertionError("unconfirmed current geometry accepted")
    assert engine.calls==0


def load_tests(loader, tests, pattern):
    """Include calibrated digit public seam in repository unittest discovery."""
    import unittest
    return unittest.TestSuite(unittest.FunctionTestCase(test) for test in (
        test_confirmed_calibrated_digits_preserve_ids_significance_and_zero,
        test_unknown_adjacent_roll_is_not_filled_by_first_candidate,
        test_bad_alignment_never_calls_engine_or_fills_from_reference,
        test_stale_geometry_never_calls_engine,
    ))
