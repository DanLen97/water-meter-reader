"""Public recognition seam: independent synthetic geometry, not hardware."""
import unittest
from PIL import Image, ImageDraw
from reader.dials import DialCalibration, recognize_dial

def face(endpoint=(115,36)):
    image=Image.new("RGB",(150,144),(212,212,212))
    draw=ImageDraw.Draw(image)
    draw.ellipse((9,6,137,134),outline=(55,55,55),width=3)
    draw.line((73,70,*endpoint),fill=(28,28,28),width=4)
    draw.ellipse((70,67,76,73),fill=(28,28,28))
    return image

class DialRecognitionTests(unittest.TestCase):
    def test_clockwise_positive_turn(self):
        # Vector (42,-34) is ~51°, inside 36–72° cell (one division).
        result=recognize_dial(face(), DialCalibration((73,70),(73,16),True,1000,1000))
        self.assertEqual(result.contribution_ml,1000)
        self.assertEqual(result.reason,"candidate")
        self.assertAlmostEqual(result.angle.detected_angle_deg,51.0,delta=2)

    def test_counterclockwise_with_nonvertical_zero(self):
        # Zero is right, pointer up-right; CCW phase 39°, 1 division.
        result=recognize_dial(face(), DialCalibration((73,70),(128,70),False,10000,10000))
        self.assertEqual(result.contribution_ml,None) # 39° too close to boundary 36°
        self.assertEqual(result.reason,"boundary_ambiguous")

    def test_counterclockwise_exact_candidate(self):
        # Zero down, pointer up-right gives CCW phase ~129°, 3 divisions.
        result=recognize_dial(face(), DialCalibration((73,70),(73,125),False,10000,10000))
        self.assertEqual(result.contribution_ml,30000)

    def test_subdivision_exact_quantum(self):
        # 51° in 36–54° half-division bin, but ~3° from boundary: reject.
        result=recognize_dial(face(), DialCalibration((73,70),(73,16),True,1000,500))
        self.assertIsNone(result.contribution_ml)

    def test_missing_needle_has_no_value(self):
        image=Image.new("RGB",(150,144),(212,212,212))
        self.assertIsNone(recognize_dial(image,DialCalibration((73,70),(73,16),True,1000,1000)).contribution_ml)

    def test_glare_is_not_clear(self):
        image=face();ImageDraw.Draw(image).ellipse((65,15,125,70),fill="white")
        result=recognize_dial(image,DialCalibration((73,70),(73,16),True,1000,1000))
        self.assertIsNone(result.contribution_ml)
        self.assertNotEqual(result.reason,"candidate")

    def test_competing_needle_is_not_guessed(self):
        image=face();ImageDraw.Draw(image).line((73,70,30,110),fill=(28,28,28),width=4)
        result=recognize_dial(image,DialCalibration((73,70),(73,16),True,1000,1000))
        self.assertIsNone(result.contribution_ml)

    def test_occluded_center_ray(self):
        image=face();ImageDraw.Draw(image).rectangle((90,48,107,63),fill=(212,212,212))
        result=recognize_dial(image,DialCalibration((73,70),(73,16),True,1000,1000))
        self.assertIsNone(result.contribution_ml)

    def test_wrap_is_uncertain(self):
        image=face((73,15))
        result=recognize_dial(image,DialCalibration((73,70),(73,16),True,1000,1000))
        self.assertIsNone(result.contribution_ml)
        self.assertEqual(result.reason,"boundary_ambiguous")

    def test_invalid_scale_geometry(self):
        for cal in (DialCalibration((73,70),(73,70),True,1000,1000),
                    DialCalibration((73,70),(73,16),True,1000,333),
                    DialCalibration((73,70),(73,16),1,1000,1000),
                    DialCalibration((73,70),(73,16),True,2**63,1),
                    DialCalibration((73,70),(73,160),True,1000,1000)):
            with self.subTest(cal=cal),self.assertRaises(ValueError):
                recognize_dial(face(),cal)

    def test_batch_omitted_and_failed_configured_regions(self):
        from reader.dials import recognize_dials
        c=DialCalibration((73,70),(73,16),True,1000,1000)
        self.assertEqual(recognize_dials([]).contributions_ml,())
        batch=recognize_dials([(face(),c)]*4)
        self.assertEqual(batch.contributions_ml,(1000,1000,1000,1000))
        batch=recognize_dials([(face(),c),(Image.new("RGB",(150,144),(212,212,212)),c)])
        self.assertIsNone(batch.contributions_ml)
        self.assertEqual(len(batch.observations),2)
        with self.assertRaises(ValueError):recognize_dials([(face(),c)]*5)

    def test_literal_wrap_candidate_both_sides_without_history(self):
        from reader.dials import AngleEvidence, map_angle
        cal=DialCalibration((73,70),(73,16),True,1000,1000)
        def evidence(deg):
            return AngleEvidence(deg,3,"ok",40,4,(1.,1.,1.),5.,0.)
        self.assertEqual(map_angle(evidence(351),cal).contribution_ml,9000)
        self.assertEqual(map_angle(evidence(9),cal).contribution_ml,0)
        self.assertIsNone(map_angle(evidence(359),cal).contribution_ml)
        self.assertIsNone(map_angle(evidence(1),cal).contribution_ml)

    def test_malformed_angle_is_unknown(self):
        from reader.dials import AngleEvidence, map_angle
        cal=DialCalibration((73,70),(73,16),True,1000,1000)
        for angle in (None,float("nan"),-60,999):
            evidence=AngleEvidence(angle,3,"ok",40,4,(1.,1.,1.),5.,0.)
            result=map_angle(evidence,cal)
            self.assertIsNone(result.contribution_ml)
            self.assertEqual(result.reason,"invalid_angle_evidence")
