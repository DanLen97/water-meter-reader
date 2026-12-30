"""Public pure calibration seam: exact stored geometry and confirmation policy."""
import unittest

from reader.calibration import (
    CalibrationError, orientation_frame, reproject_geometry, validate_geometry,
    geometry_anchors, project_anchored_geometry, confirmed_resolution_ml,
    validate_operation, DEFAULT_OPERATION,
)

DIMENSIONS={"width":801,"height":499}
BASE={"quarter_turns":0,"fine_millidegrees":0}
DIGIT={"id":"digit1","rect":{"x":100000,"y":200000,"width":200000,"height":100000},"exponent":1}
DIAL={"id":"dial1","rect":{"x":400000,"y":600000,"width":200000,"height":200000},
      "center":{"x":500000,"y":700000},"zero":{"x":500000,"y":600000},"direction":"cw","exponent":-1}


class GeometryTests(unittest.TestCase):
    def test_quarter_turn_and_fine_angle_match_shared_pixel_edge_fixtures(self):
        old=orientation_frame(DIMENSIONS,BASE)
        self.assertEqual((old.width,old.height),(801,499))
        rotated=orientation_frame(DIMENSIONS,{"quarter_turns":1,"fine_millidegrees":0})
        self.assertEqual((rotated.width,rotated.height),(499,801))
        result=reproject_geometry([DIGIT],[DIAL],old,rotated)
        self.assertEqual(result["digits"],[{**DIGIT,"rect":{"x":700000,"y":100000,"width":100000,"height":200000}}])
        self.assertEqual(result["dials"],[{**DIAL,"rect":{"x":200000,"y":400000,"width":200000,"height":200000},
                                            "center":{"x":300000,"y":500000},"zero":{"x":400000,"y":500000}}])
        fine=orientation_frame(DIMENSIONS,{"quarter_turns":0,"fine_millidegrees":17000})
        self.assertEqual((fine.width,fine.height),(912,712))
        result=reproject_geometry([DIGIT],[DIAL],old,fine)
        self.assertEqual(result["digits"][0]["rect"],{"x":196029,"y":167367,"width":183980,"height":132806})
        self.assertEqual(result["dials"][0]["rect"],{"x":368017,"y":534130,"width":199977,"height":199828})
        self.assertEqual(result["dials"][0]["center"],{"x":468006,"y":634044})
        self.assertEqual(result["dials"][0]["zero"],{"x":484003,"y":567022})
        self.assertEqual(DIGIT["rect"],{"x":100000,"y":200000,"width":200000,"height":100000})
        self.assertEqual(DIAL["center"],{"x":500000,"y":700000})

    def test_complete_geometry_requires_unique_contiguous_exact_places_and_valid_regions(self):
        frame=orientation_frame(DIMENSIONS,BASE)
        units={"id":"digit2","rect":{"x":320000,"y":200000,"width":200000,"height":100000},"exponent":0}
        self.assertEqual(validate_geometry([DIGIT,units],[DIAL],frame,complete=True),
                         {"digits":[DIGIT,units],"dials":[DIAL]})
        self.assertEqual(validate_geometry([],[],frame),{"digits":[],"dials":[]})
        # A provisional region edit may leave gaps; final confirmation cannot.
        self.assertEqual(validate_geometry([DIGIT],[DIAL],frame),{"digits":[DIGIT],"dials":[DIAL]})
        for digits,dials in (
            ([],[]),([DIGIT],[DIAL]),([units,DIGIT],[DIAL]),
            ([DIGIT,units],[{**DIAL,"exponent":0}]),
            ([DIGIT,{**units,"id":"digit1"}],[DIAL]),
            ([DIGIT,{**units,"rect":DIGIT["rect"]}],[DIAL]),
            ([{**DIGIT,"exponent":12},{**units,"exponent":11}],[]),
        ):
            with self.subTest(digits=digits,dials=dials):
                with self.assertRaises(CalibrationError):
                    validate_geometry(digits,dials,frame,complete=True)
        for rect in (
            {"x":999999,"y":0,"width":2,"height":10000},
            {"x":0,"y":0,"width":True,"height":10000},
            {"x":0,"y":0,"width":1,"height":10000},
        ):
            with self.assertRaises(CalibrationError):
                validate_geometry([{**DIGIT,"rect":rect}],[],frame)
        for dial in (
            {**DIAL,"center":{"x":400000,"y":700000}},
            {**DIAL,"zero":DIAL["center"]},
            {**DIAL,"zero":{"x":500001,"y":700000}},
            {**DIAL,"zero":{"x":399999,"y":700000}},
            {**DIAL,"direction":"clockwise"},
        ):
            with self.assertRaises(CalibrationError):
                validate_geometry([],[dial],frame)
        with self.assertRaises(CalibrationError):
            validate_geometry([DIGIT],[{**DIAL,"id":"digit1"}],frame)

    def test_orientation_bounds_and_invalid_reprojection_fail_without_clipping(self):
        old=orientation_frame(DIMENSIONS,{"quarter_turns":0,"fine_millidegrees":45000})
        target=orientation_frame(DIMENSIONS,BASE)
        corner={"id":"corner","rect":{"x":0,"y":0,"width":100000,"height":100000},"exponent":0}
        with self.assertRaises(CalibrationError):
            reproject_geometry([corner],[],old,target)
        for value in ({"quarter_turns":True,"fine_millidegrees":0},
                      {"quarter_turns":4,"fine_millidegrees":0},
                      {"quarter_turns":0,"fine_millidegrees":45001},
                      {"quarter_turns":0,"fine_millidegrees":0.0}):
            with self.assertRaises(CalibrationError):
                orientation_frame(DIMENSIONS,value)

    def test_immutable_raw_anchors_prevent_repeated_rebox_growth_and_reanchor_only_edits(self):
        old=orientation_frame(DIMENSIONS,BASE)
        fine=orientation_frame(DIMENSIONS,{"quarter_turns":0,"fine_millidegrees":17000})
        quarter=orientation_frame(DIMENSIONS,{"quarter_turns":1,"fine_millidegrees":0})
        original={"digits":[DIGIT],"dials":[DIAL]}
        anchors=geometry_anchors(original,old)
        import copy
        snapshot=copy.deepcopy(anchors)
        fine_geometry=project_anchored_geometry(original,anchors,old,fine)
        self.assertEqual(fine_geometry,reproject_geometry([DIGIT],[DIAL],old,fine))
        quarter_geometry=project_anchored_geometry(fine_geometry,anchors,fine,quarter)
        self.assertEqual(quarter_geometry,reproject_geometry([DIGIT],[DIAL],old,quarter))
        restored=project_anchored_geometry(quarter_geometry,anchors,quarter,old)
        self.assertEqual(restored,original)
        self.assertEqual(anchors,snapshot)

        # A manual edit, not rotation alone, reanchors the changed rectangle.
        edited=copy.deepcopy(quarter_geometry)
        edited["digits"][0]["rect"]["x"]+=10000
        updated=geometry_anchors(edited,quarter,previous_geometry=quarter_geometry,previous_anchors=anchors)
        self.assertEqual(updated["dial1"],anchors["dial1"])
        self.assertNotEqual(updated["digit1"],anchors["digit1"])
        back=project_anchored_geometry(edited,updated,quarter,old)
        self.assertEqual(back["digits"][0]["rect"],{**DIGIT["rect"],"y":190000})
        self.assertEqual(back["dials"],[DIAL])
        self.assertEqual(anchors,snapshot)

    def test_confirmed_resolution_is_exact_integer_millilitres(self):
        frame=orientation_frame(DIMENSIONS,BASE)
        geometry={"digits":[{**DIGIT,"exponent":-6}],"dials":[]}
        self.assertEqual(confirmed_resolution_ml(geometry,frame),1)
        geometry={"digits":[{**DIGIT,"exponent":0}],"dials":[]}
        self.assertEqual(confirmed_resolution_ml(geometry,frame),1000000)

    def test_operation_values_are_bounded_exact_and_require_explicit_complete_baseline(self):
        self.assertEqual(validate_operation(DEFAULT_OPERATION),DEFAULT_OPERATION)
        with self.assertRaises(CalibrationError):
            validate_operation(DEFAULT_OPERATION,complete=True)
        desired={**DEFAULT_OPERATION,"baseline_m3":"00012.000010",
                 "max_rate_m3_per_hour":"0000.123456","interval_seconds":600,
                 "frames_per_attempt":3,"retry_count":2,"ha_included":True}
        self.assertEqual(validate_operation(desired,complete=True),{**desired,
                         "baseline_m3":"12.00001","max_rate_m3_per_hour":"0.123456"})
        for key,bad in (
            ("baseline_m3",1.25),("baseline_m3","1.0000001"),
            ("max_rate_m3_per_hour","0"),("max_rate_m3_per_hour","1e3"),
            ("interval_seconds",29),("interval_seconds",86401),("interval_seconds",True),
            ("frames_per_attempt",1),("frames_per_attempt",11),
            ("retry_count",-1),("retry_count",6),("ha_included",1),
        ):
            with self.subTest(key=key,bad=bad):
                with self.assertRaises(CalibrationError):
                    validate_operation({**desired,key:bad})
        self.assertEqual(validate_operation({**desired,"baseline_m3":"0"},complete=True)["baseline_m3"],"0")

    def test_confirmed_regions_cannot_be_in_rotated_blank_padding(self):
        frame=orientation_frame(DIMENSIONS,{"quarter_turns":0,"fine_millidegrees":45000})
        blank={"id":"blank-corner","rect":{"x":0,"y":0,"width":100000,"height":100000},"exponent":0}
        self.assertEqual(validate_geometry([blank],[],frame)["digits"],[blank])
        with self.assertRaisesRegex(CalibrationError,"rotated source image"):
            validate_geometry([blank],[],frame,complete=True)
        center={"id":"center-digit","rect":{"x":440000,"y":450000,"width":120000,"height":100000},"exponent":0}
        self.assertEqual(validate_geometry([center],[],frame,complete=True)["digits"],[center])
        # Exact left/top image edges on 90-degree orientation remain valid.
        quarter=orientation_frame(DIMENSIONS,{"quarter_turns":1,"fine_millidegrees":0})
        self.assertEqual(validate_geometry([blank],[],quarter,complete=True)["digits"],[blank])
