"""Actual calibrated region and context extraction, synthetic images only."""
import math
from PIL import Image,ImageDraw

from reader.wheel_phase import PhasePolicy
from reader.wheel_phase_calibration import recognize_reference_wheel_phases

CONFIG={
    "calibration_status":"confirmed","geometry_revision":4,"confirmed_geometry_revision":4,
    "reference":{"digest":"1"*64,"width":200,"height":120},
    "orientation":{"quarter_turns":0,"fine_millidegrees":0},
    "digits":[{"id":"ten","rect":{"x":100000,"y":200000,"width":160000,"height":400000},"exponent":1},
              {"id":"one","rect":{"x":500000,"y":200000,"width":160000,"height":400000},"exponent":0}],
    "dials":[],"resolution_ml":"1000000",
}
class Engine:
    def __init__(self):self.calls=0
    def infer(self,cell,context):
        self.calls+=1
        assert cell.size==(32,48)
        assert context.size==(64,48)
        assert context.crop((16,0,48,48)).tobytes()==cell.tobytes()
        return tuple(math.log(.99 if i==70 else 1e-12) for i in range(100))

def test_reference_phase_adapter_keeps_exact_region_order_and_never_computes_volume():
    image=Image.new("RGB",(200,120),"white")
    d=ImageDraw.Draw(image)
    d.line([(27,35),(44,35),(33,60)],fill="black",width=5)
    d.line([(107,35),(124,35),(113,60)],fill="black",width=5)
    engine=Engine()
    items=recognize_reference_wheel_phases(image,CONFIG,engine,PhasePolicy())
    assert [(r.region_id,r.exponent,r.evidence.candidate) for r in items]==[("ten",1,7),("one",0,7)]
    assert engine.calls==2


def test_reference_edge_does_not_fabricate_neighbor_context():
    image=Image.new("RGB",(200,120),"white")
    config={**CONFIG,"digits":[{**CONFIG["digits"][1],"rect":{"x":0,"y":200000,
              "width":160000,"height":400000}}]}
    engine=Engine()
    items=recognize_reference_wheel_phases(image,config,engine,PhasePolicy())
    assert len(items)==1 and items[0].region_id=="one"
    assert items[0].evidence.reason=="context_outside_reference"
    assert items[0].evidence.candidate is None
    assert engine.calls==0


def load_tests(loader, tests, pattern):
    import unittest
    return unittest.TestSuite(unittest.FunctionTestCase(test) for test in (
        test_reference_phase_adapter_keeps_exact_region_order_and_never_computes_volume,
        test_reference_edge_does_not_fabricate_neighbor_context,
    ))
