"""Public calibrated region-crop and dial evidence integration, synthetic only."""
from copy import deepcopy
import unittest
from PIL import Image,ImageDraw
from reader.calibration import orientation_frame,CalibrationError
from reader.region_crop import crop_region,confirmed_geometry,pixel_point
from reader.dial_calibration import recognize_calibrated_dials

def configuration(dials=True):
    return {"reference":{"digest":"a"*64,"width":600,"height":400},
            "orientation":{"quarter_turns":0,"fine_millidegrees":0},
            "revision":7,"geometry_revision":4,"confirmed_geometry_revision":4,
            "calibration_status":"confirmed",
            "digits":[{"id":"digit-a","rect":{"x":100000,"y":100000,"width":100000,"height":150000},"exponent":0}],
            "dials":[{"id":"dial-a","rect":{"x":200000,"y":500000,"width":250000,"height":350000},
                      "center":{"x":325000,"y":675000},"zero":{"x":325000,"y":500000},
                      "direction":"cw","exponent":-1}] if dials else []}

def frame_image():
    image=Image.new("RGB",(600,400),(212,212,212))
    draw=ImageDraw.Draw(image)
    draw.ellipse((130,205,260,335),outline=(55,55,55),width=3)
    draw.line((195,270,237,236),fill=(28,28,28),width=4)
    draw.ellipse((192,267,198,273),fill=(28,28,28))
    return image

class CalibratedDialTests(unittest.TestCase):
    def test_exact_pixel_crop_with_edge_zero_and_decimal_place(self):
        image=frame_image();cfg=configuration()
        batch=recognize_calibrated_dials(image,cfg)
        self.assertEqual(batch.contributions_ml,(100000,))
        self.assertEqual(batch.resolution_ml,100000)
        evidence=batch.regions[0]
        self.assertEqual((evidence.region_id,evidence.exponent,evidence.candidate),("dial-a",-1,1))
        self.assertEqual(evidence.contribution_ml,100000)
        self.assertEqual(evidence.status,"candidate")
        self.assertAlmostEqual(evidence.angle_deg,51.3,delta=2)
        self.assertAlmostEqual(evidence.zero_angle_deg,0,delta=.01)

    def test_pixel_aspect_conversion_zero_vector(self):
        frame=orientation_frame({"width":640,"height":480},{"quarter_turns":0,"fine_millidegrees":0})
        center=pixel_point({"x":500000,"y":375000},frame,160,60)
        zero=pixel_point({"x":600000,"y":275000},frame,160,60)
        self.assertEqual(center,(159.5,119.5))
        self.assertEqual(zero,(223.5,71.5))
        self.assertEqual((zero[0]-center[0],zero[1]-center[1]),(64,-48))
        image=Image.new("RGB",(640,480),"white")
        crop,left,top=crop_region(image,frame,{"x":251001,"y":125002,"width":498999,"height":499998})
        self.assertEqual((left,top,crop.size),(160,60,(320,240)))

    def test_no_dials_and_missing_alignment(self):
        image=frame_image()
        self.assertEqual(recognize_calibrated_dials(image,configuration(False)).contributions_ml,())
        result=recognize_calibrated_dials(None,configuration())
        self.assertIsNone(result.contributions_ml)
        self.assertEqual(result.regions[0].reason,"alignment_unavailable")
        self.assertEqual(result.regions[0].zero_angle_deg,0)
        self.assertIsNone(result.regions[0].angle_deg)
        wrong=recognize_calibrated_dials(image.resize((400,600)),configuration())
        self.assertIsNone(wrong.contributions_ml)
        self.assertEqual(wrong.regions[0].reason,"alignment_canvas_mismatch")

    def test_unconfirmed_or_inconsistent_geometry_rejected(self):
        for changes in ({"calibration_status":"needs_confirmation"},
                        {"confirmed_geometry_revision":3},{"resolution_ml":"1"},
                        {"geometry_revision":True}):
            cfg=configuration();cfg.update(changes)
            with self.subTest(changes=changes),self.assertRaises(CalibrationError):
                recognize_calibrated_dials(frame_image(),cfg)

    def test_configured_second_dial_failure_invalidates_batch(self):
        image=frame_image();cfg=configuration()
        cfg["dials"].append({"id":"dial-b","rect":{"x":600000,"y":500000,"width":250000,"height":350000},
                             "center":{"x":725000,"y":675000},"zero":{"x":725000,"y":500000},
                             "direction":"ccw","exponent":-2})
        result=recognize_calibrated_dials(image,cfg)
        self.assertEqual(len(result.regions),2)
        self.assertEqual(result.regions[0].contribution_ml,100000)
        self.assertIsNone(result.regions[1].contribution_ml)
        self.assertIsNone(result.contributions_ml)
        self.assertEqual(result.resolution_ml,10000)

    def test_near_zero_wrap_requires_review(self):
        image=frame_image();d=ImageDraw.Draw(image)
        d.rectangle((120,200,269,339),fill=(212,212,212))
        d.line((195,270,195,217),fill=(28,28,28),width=4)
        result=recognize_calibrated_dials(image,configuration())
        self.assertEqual(result.regions[0].reason,"boundary_ambiguous")
        self.assertIsNone(result.contributions_ml)

    def test_large_crop_is_isotropically_reduced(self):
        cfg=configuration()
        cfg["reference"].update(width=2400,height=1600)
        image=frame_image().resize((2400,1600),Image.Resampling.BICUBIC)
        result=recognize_calibrated_dials(image,cfg)
        self.assertEqual(result.contributions_ml,(100000,))
        self.assertAlmostEqual(result.regions[0].zero_angle_deg,0,delta=.1)

    def test_geometry_too_small_returns_unreadable(self):
        cfg=configuration()
        cfg["dials"][0].update(rect={"x":200000,"y":500000,"width":50000,"height":50000},
                              center={"x":225000,"y":525000},zero={"x":225000,"y":500000})
        result=recognize_calibrated_dials(frame_image(),cfg)
        self.assertIsNone(result.contributions_ml)
        self.assertEqual(result.regions[0].reason,"unsupported_crop")

    def test_quarter_turn_geometry_retains_relative_angle_and_exact_value(self):
        image=frame_image().transpose(Image.Transpose.ROTATE_270)
        cfg=configuration()
        cfg["orientation"]["quarter_turns"]=1
        cfg["digits"][0]["rect"]={"x":750000,"y":100000,"width":150000,"height":100000}
        region=cfg["dials"][0]
        region.update(rect={"x":150000,"y":200000,"width":350000,"height":250000},
                      center={"x":325000,"y":325000},zero={"x":500000,"y":325000})
        result=recognize_calibrated_dials(image,cfg)
        self.assertEqual(result.contributions_ml,(100000,))
        evidence=result.regions[0]
        self.assertAlmostEqual(evidence.zero_angle_deg,90,delta=.1)
        self.assertAlmostEqual(evidence.angle_deg,141.3,delta=2)
        self.assertAlmostEqual(evidence.phase_deg,51.3,delta=2)

    def test_verified_exif_jpeg_fine_rotation_and_alignment_use_actual_observation(self):
        import io,random,hashlib
        from reader.images import verify_jpeg
        from reader.vision import oriented_image,align_observation
        from reader.calibration import reproject_geometry
        # Independent static texture spread across the frame. The dial
        # and digit rectangles are masked by the actual alignment adapter.
        reference=frame_image()
        static=ImageDraw.Draw(reference);rng=random.Random(92127)
        for _ in range(480):
            x,y=rng.randint(20,565),rng.randint(20,365)
            if 95<x<290 and 175<y<355 or 40<x<145 and 25<y<115:
                continue
            tone=rng.randint(35,165)
            static.rectangle((x,y,x+rng.randint(5,20),y+rng.randint(5,14)),fill=(tone,tone,tone))
        # Raw JPEG has EXIF 6; decoding should restore original posture.
        def jpeg(im):
            buffer=io.BytesIO();exif=Image.Exif();exif[274]=6
            im.transpose(Image.Transpose.ROTATE_90).save(buffer,"JPEG",quality=96,exif=exif)
            return verify_jpeg(buffer.getvalue())
        old=jpeg(reference)
        cfg=configuration();cfg["reference"]["digest"]=old.digest
        old_frame=orientation_frame({"width":600,"height":400},cfg["orientation"])
        cfg["orientation"]={"quarter_turns":1,"fine_millidegrees":5000}
        new_frame=orientation_frame({"width":600,"height":400},cfg["orientation"])
        cfg.update(reproject_geometry(cfg["digits"],cfg["dials"],old_frame,new_frame))
        original_config=deepcopy(cfg)
        # Explicit reference diagnostics are separate from an observed reading.
        preview=oriented_image(old,cfg["orientation"])
        self.assertEqual(preview.size,(new_frame.width,new_frame.height))
        reference_candidate=recognize_calibrated_dials(preview,cfg)
        self.assertEqual(reference_candidate.contributions_ml,(100000,),reference_candidate)
        self.assertAlmostEqual(reference_candidate.regions[0].zero_angle_deg,95,delta=.1)

        # New dial angle 126° (three divisions), while the camera moved.
        obs=reference.copy();d=ImageDraw.Draw(obs)
        d.rectangle((120,200,269,339),fill=(212,212,212))
        d.ellipse((130,205,260,335),outline=(55,55,55),width=3)
        d.line((195,270,238,301),fill=(28,28,28),width=4)
        d.ellipse((192,267,198,273),fill=(28,28,28))
        obs=obs.transform(obs.size,Image.Transform.AFFINE,(1,0,-4,0,1,2),
                          resample=Image.Resampling.BICUBIC,fillcolor=(212,212,212))
        new=jpeg(obs)
        result,aligned=align_observation(old,new,cfg)
        self.assertTrue(result.accepted,result)
        actual=recognize_calibrated_dials(aligned,cfg)
        self.assertEqual(actual.contributions_ml,(300000,),actual)
        self.assertAlmostEqual(actual.regions[0].phase_deg,126,delta=4)
        self.assertEqual(cfg,original_config)
        self.assertEqual(hashlib.sha256(old.data).hexdigest(),old.digest)

        rejected,missing=align_observation(old,jpeg(Image.new("RGB",(600,400),(212,212,212))),cfg)
        self.assertFalse(rejected.accepted)
        self.assertIsNone(missing)
        self.assertIsNone(recognize_calibrated_dials(missing,cfg).contributions_ml)
