from dataclasses import replace
import unittest
from reader.manual_bootstrap import BootstrapContext,bootstrap_proof,serialize_context,deserialize_context
from reader.roller_corroboration import Wheel,Capture
from reader.physics_context import Identity,Limits

def fixture():
    identity=Identity("meter","source","calibration","acquisition","manual","config")
    bounds=tuple((48*i,48*(i+1)) for i in range(8))
    frames=tuple(Capture(identity,f"frame-{i}",i+1,11000+i*1000,str(i)*64,True,
        tuple(Wheel(j,"matched",n,(885900 if i==0 else 952100) if j==7 else 900000,750000,j*12+5,0.)
              for j,n in enumerate(map(int,"12345671"))),11000+i*1000,8) for i in range(2))
    return BootstrapContext(identity,12345671,10000,0,-1,Limits(1,3600,2,1000,120000,120000,86400000,None),
        True,10500,10500,12500,frames,"session",bounds)

class BootstrapProofTests(unittest.TestCase):
    def test_exact_weak_and_strong_both_orders(self):
        c=fixture();p=bootstrap_proof(c)
        self.assertEqual((p.raw_ml,p.observation_index,p.weak_score_ppm,p.strong_score_ppm),(12345671,1,885900,952100))
        self.assertEqual(deserialize_context(serialize_context(c)),c)
        a,b=c.frames
        swapped=replace(c,frames=(replace(a,wheels=b.wheels),replace(b,wheels=a.wheels)))
        self.assertEqual(bootstrap_proof(swapped).observation_index,0)

    def test_reject_weak_leading_conflicting_absent_invalid_and_normal_priority(self):
        c=fixture();a,b=c.frames
        for changes in ({"raw_score_ppm":849999},{"raw_score_ppm":900000},{"raw_class":2},{"reason":"absent"},{"offset":.5012},{"presence_ppm":749999}):
            self.assertIsNone(bootstrap_proof(replace(c,frames=(replace(a,wheels=(*a.wheels[:-1],replace(a.wheels[-1],**changes))),b))))
        self.assertIsNone(bootstrap_proof(replace(c,frames=(replace(a,wheels=(replace(a.wheels[0],raw_score_ppm=899999),*a.wheels[1:])),b))))
        self.assertIsNone(bootstrap_proof(replace(c,frames=(a,replace(b,wheels=(*b.wheels[:-1],replace(b.wheels[-1],raw_score_ppm=949999)))))))

    def test_time_rate_replay_and_identity(self):
        c=fixture();a,b=c.frames
        for changes in ({"clock_verified":False},{"baseline_ms":11001},{"baseline_ms":0},{"baseline_ml":12345672},
                        {"baseline_ml":12345670},{"limits":replace(c.limits,long_gap_ms=2000)},
                        {"limits":replace(c.limits,capacity_ml=100000000)},
                        {"frames":(a,replace(b,digest=a.digest))},{"frames":(a,replace(b,identity=replace(c.identity,source="other")))}):
            self.assertIsNone(bootstrap_proof(replace(c,**changes)),changes)
        self.assertIsNone(deserialize_context(serialize_context(c)+" "))
