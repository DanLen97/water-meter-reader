"""Bounded reference sample cache and literal identity warp, synthetic only."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
import io
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from reader.alignment import _PreparedAlignmentReference
from reader.images import verify_jpeg
from reader import phase_runtime as pr
from test_alignment import frame,moved


def jpeg(im):
    stream=io.BytesIO()
    im.save(stream,"JPEG",quality=95)
    return verify_jpeg(stream.getvalue())


def config(ref,angle=0):
    return {"id":"synthetic-meter","source_id":"synthetic-source","revision":2,"source_revision":1,
            "geometry_revision":1,"confirmed_geometry_revision":1,
            "calibration_status":"confirmed",
            "reference":{"digest":ref.digest,"width":ref.width,"height":ref.height},
            "orientation":{"quarter_turns":0,"fine_millidegrees":angle},
            "digits":[{"id":"digit-a","exponent":1,"rect":{"x":400000,"y":400000,"width":75000,"height":150000}},
                      {"id":"digit-b","exponent":0,"rect":{"x":500000,"y":400000,"width":75000,"height":150000}}],
            "dials":[]}


def old_transform(upright,c,s,ox,oy):
    return upright.transform(upright.size,Image.Transform.AFFINE,
                            (c,-s,ox,s,c,oy),resample=Image.Resampling.BICUBIC,
                            fillcolor=(0,0,0))


def oracle(reference,observation,configuration,plan_builder):
    """Use original full reference preparation and warp over the same search."""
    def prepare(ref,cfg,fr,geometry,plan_builder,masks):
        return pr.oriented_image(ref,cfg["orientation"])
    with patch.object(pr,"_cached_reference_alignment",side_effect=prepare),patch.object(
            pr,"_resample_aligned",side_effect=old_transform):
        return pr._align_context_observation(reference,observation,configuration,plan_builder)


def equal_results(case,result,baseline):
    case.assertEqual(result[0],baseline[0])
    case.assertEqual(result[2],baseline[2])
    if baseline[1] is None:
        case.assertIsNone(result[1])
    else:
        case.assertEqual(result[1].size,baseline[1].size)
        case.assertEqual(result[1].mode,baseline[1].mode)
        case.assertEqual(result[1].tobytes(),baseline[1].tobytes())


class PreparationCacheTests(unittest.TestCase):
    def setUp(self):
        cache=pr._ReferenceAlignmentCache()
        self.cache=cache
        patcher=patch.object(pr,"_REFERENCE_ALIGNMENT_CACHE",cache)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_exact_alignment_and_pixels_with_warm_cache_and_rejections(self):
        im=frame(7141);ref=jpeg(im)
        glare=im.copy();ImageDraw.Draw(glare).rectangle((345,305,635,475),fill="white")
        repeated=Image.new("RGB",im.size,"white");d=ImageDraw.Draw(repeated)
        for x in range(0,640,12):
            for y in range(0,480,12):
                d.rectangle((x,y,x+5,y+5),fill="black")
        images=[ref,jpeg(moved(im,dx=5,dy=-3,angle=1.5)),jpeg(moved(im,dx=38)),
                jpeg(glare),jpeg(frame(8171))]
        for angle in (0,-14000):
            cfg=config(ref,angle)
            for builder in (pr._window_plan,pr._plan):
                for observation in images:
                    with self.subTest(angle=angle,builder=builder.__name__,observation=observation.digest):
                        result=pr._align_context_observation(ref,observation,cfg,builder)
                        baseline=oracle(ref,observation,cfg,builder)
                        equal_results(self,result,baseline)
        for invalid in (jpeg(repeated),jpeg(Image.new("RGB",im.size,"gray"))):
            cfg=config(invalid)
            result=pr.align_window_observation(invalid,invalid,cfg)
            baseline=oracle(invalid,invalid,cfg,pr._window_plan)
            self.assertFalse(result[0].accepted)
            equal_results(self,result,baseline)

    def test_cache_hit_skips_reference_decode_and_keeps_only_small_immutable_samples(self):
        im=frame();ref=jpeg(im);obs=jpeg(moved(im,dx=2))
        cfg=config(ref,-14000)
        with patch.object(pr,"oriented_image",wraps=pr.oriented_image) as spy:
            first=pr.align_window_observation(ref,obs,cfg)
            second=pr.align_window_observation(ref,obs,cfg)
        equal_results(self,first,second)
        self.assertEqual([x.args[0] for x in spy.call_args_list],[ref,obs,obs])
        cached=self.cache._entry[1]
        self.assertIs(type(cached),_PreparedAlignmentReference)
        self.assertIs(type(cached.samples),tuple)
        self.assertIs(type(cached.values),tuple)
        self.assertLessEqual(len(cached.samples),448)
        self.assertFalse(any(isinstance(v,(Image.Image,bytes,np.ndarray)) for v in vars(cached).values()))
        self.assertFalse(any(isinstance(v,(Image.Image,bytes,np.ndarray)) for v in self.cache._entry[0]))

    def test_changes_invalidate_even_when_window_bounds_unchanged(self):
        im=frame();ref=jpeg(im);obs=jpeg(moved(im,dx=2));cfg=config(ref)
        variants=[]
        for key,value in (("id","another-meter"),("source_id","another-source"),("revision",3),("source_revision",2)):
            modified=deepcopy(cfg);modified[key]=value;variants.append(modified)
        revised=deepcopy(cfg);revised["geometry_revision"]=revised["confirmed_geometry_revision"]=2
        variants.append(revised)
        # Exponents / IDs are part of the confirmed calibration, even if the
        # whole strip mask is identical. Orientation also controls footprint.
        changed=deepcopy(cfg);changed["digits"][0]["id"]="new-a";variants.append(changed)
        changed_exponent=deepcopy(cfg);changed_exponent["digits"][0]["exponent"]=2;changed_exponent["digits"][1]["exponent"]=1;variants.append(changed_exponent)
        moved_box=deepcopy(cfg);moved_box["digits"][0]["rect"]["y"]+=5000;variants.append(moved_box)
        turned=deepcopy(cfg);turned["orientation"]["fine_millidegrees"]=5000;variants.append(turned)
        for modified in variants:
            pr.align_window_observation(ref,obs,cfg)
            with patch.object(pr,"oriented_image",wraps=pr.oriented_image) as spy:
                result=pr.align_window_observation(ref,obs,modified)
            self.assertEqual([x.args[0] for x in spy.call_args_list],[ref,obs])
            equal_results(self,result,oracle(ref,obs,modified,pr._window_plan))

        # Different plan and separately calibrated JPEG cannot reuse old samples.
        pr.align_window_observation(ref,obs,cfg)
        with patch.object(pr,"oriented_image",wraps=pr.oriented_image) as spy:
            pr.align_phase_observation(ref,obs,cfg)
        self.assertEqual([x.args[0] for x in spy.call_args_list],[ref,obs])
        other=jpeg(frame(2893));other_config=config(other)
        with patch.object(pr,"oriented_image",wraps=pr.oriented_image) as spy:
            pr.align_window_observation(other,other,other_config)
        self.assertEqual([x.args[0] for x in spy.call_args_list],[other,other])
        # Only one entry: switching back misses.
        with patch.object(pr,"oriented_image",wraps=pr.oriented_image) as spy:
            pr.align_window_observation(ref,obs,cfg)
        self.assertEqual([x.args[0] for x in spy.call_args_list],[ref,obs])

    def test_forged_bytes_and_unconfirmed_configuration_cannot_hit(self):
        ref=jpeg(frame());other=jpeg(frame(123));cfg=config(ref)
        pr.align_window_observation(ref,ref,cfg)
        forged=replace(ref,data=other.data)
        self.assertEqual(pr.align_window_observation(forged,ref,cfg)[0].reason,"invalid_reference")
        invalid=deepcopy(cfg);invalid["confirmed_geometry_revision"]=0
        self.assertEqual(pr.align_window_observation(ref,ref,invalid)[0].reason,"invalid_reference")
        mismatch=replace(ref,width=ref.width-1)
        self.assertEqual(pr.align_window_observation(mismatch,ref,cfg)[0].reason,"unconfirmed_reference")
        self.assertEqual(pr.align_window_observation(ref,forged,cfg)[0].reason,"invalid_reference")

    def test_concurrent_distinct_reference_keys_do_not_share_samples(self):
        im=frame(7141);other=frame(8192)
        ref1,ref2=jpeg(im),jpeg(other)
        obs1,obs2=jpeg(moved(im,dx=3)),jpeg(moved(other,dx=-3))
        cfg1,cfg2=config(ref1,5000),config(ref2,-5000)
        cfg2["id"]="second-meter"
        inputs=((ref1,obs1,cfg1),(ref2,obs2,cfg2))*2
        with ThreadPoolExecutor(max_workers=2) as pool:
            outputs=list(pool.map(lambda args:pr.align_window_observation(*args),inputs))
        for args,result in zip(inputs,outputs):
            equal_results(self,result,oracle(*args,pr._window_plan))

    def test_literal_identity_transform_exact_random_pixels(self):
        rng=np.random.default_rng(998)
        for w,h in ((1,1),(3,2),(4,5),(100,131),(640,480),(1600,1200)):
            im=Image.fromarray(rng.integers(0,256,(h,w,3),dtype=np.uint8))
            self.assertEqual(pr._resample_aligned(im,1,0,0,0).tobytes(),
                             old_transform(im,1,0,0,0).tobytes())
        im=frame()
        self.assertEqual(pr._resample_aligned(im,1,0,.5,0).tobytes(),
                         old_transform(im,1,0,.5,0).tobytes())


if __name__=="__main__":
    unittest.main()
