"""Synthetic static texture and independently transformed observation."""
import random
import unittest
from unittest.mock import patch
import numpy as np
from PIL import Image,ImageDraw,ImageFilter
from reader.alignment import align_reference, _bilinear_samples

def frame(seed=111):
    rng=random.Random(seed)
    im=Image.new("RGB",(640,480),(180,181,178));d=ImageDraw.Draw(im)
    for i in range(90):
        x,y=rng.randint(35,585),rng.randint(35,430)
        r=rng.randint(4,17);tone=rng.randint(30,145)
        d.rectangle((x,y,x+r*2,y+r),fill=(tone,tone,tone))
        d.line((x,y,x+r,y+r*2),fill=(tone,tone,tone),width=2)
    d.rectangle((240,170,399,309),fill=(30,30,30))
    return im

VARIABLE=(375000,354167,250000,291667) # x=240,y=170,w=160,h=140 (normalized)

def moved(ref,dx=0,dy=0,angle=0):
    # Pillow rotate positive CCW, contract positive clockwise.
    im=ref.rotate(-angle,resample=Image.Resampling.BILINEAR,expand=False,fillcolor=(180,181,178))
    return im.transform(im.size,Image.Transform.AFFINE,(1,0,-dx,0,1,-dy),
                        resample=Image.Resampling.BILINEAR,fillcolor=(180,181,178))

def scalar_samples(b,w,h,coordinates,dx,dy):
    """Previous scalar sampler: exact regression oracle, not production code."""
    b=b.tobytes()
    readings=[]
    for x,y in coordinates.T.tolist():
        x+=dx; y+=dy
        if not (0<=x<w-1 and 0<=y<h-1):
            return None
        xx,yy=int(x),int(y);fx,fy=x-xx,y-yy;j=yy*w+xx
        readings.append((1-fy)*((1-fx)*b[j]+fx*b[j+1])+fy*((1-fx)*b[j+w]+fx*b[j+w+1]))
    return readings


class VectorizedAlignmentTests(unittest.TestCase):
    def test_exact_scalar_interpolation_and_bounds(self):
        rng=np.random.default_rng(4137)
        w,h=320,240
        b=rng.integers(0,256,w*h,dtype=np.uint8)
        points=rng.uniform([0,0],[w-1,h-1],size=(448,2)).T
        for dx,dy in [(0,0),(.5,-.5),(-1,1),(3,-4),(500,0)]:
            safe=points if not (dx or dy) else points[:,20:100]
            self.assertEqual(_bilinear_samples(b,w,h,safe,dx,dy),scalar_samples(b,w,h,safe,dx,dy))
        boundary=np.asarray([[0.,w-1],[0.,h-1]])
        self.assertIsNone(_bilinear_samples(b,w,h,boundary,0,0))

    def test_scalar_search_exact_result_and_rejections(self):
        ref=frame(7141)
        glare=ref.copy();ImageDraw.Draw(glare).rectangle((345,305,635,475),fill="white")
        repeated=Image.new("RGB",ref.size,"white");d=ImageDraw.Draw(repeated)
        for x in range(0,640,12):
            for y in range(0,480,12):
                d.rectangle((x,y,x+5,y+5),fill="black")
        pairs=[(ref,moved(ref,dx=5,dy=-3,angle=1.5)),(ref,moved(ref,dx=20)),
               (ref,glare),(ref,frame(8171)),(repeated,repeated.copy())]
        for reference,observation in pairs:
            result=align_reference(reference,observation,variable_rects=(VARIABLE,))
            with patch("reader.alignment._bilinear_samples",scalar_samples):
                oracle=align_reference(reference,observation,variable_rects=(VARIABLE,))
            self.assertEqual(result,oracle)


def identity_texture(period=52):
    # Synthetic smooth, textured static structure with a close distinct
    # basin, independent of any camera or private meter image.
    x,y=np.meshgrid(np.arange(320),np.arange(240))
    a=np.clip(127+53*np.sin(2*np.pi*x/period)+44*np.cos(2*np.pi*y/(period*.91))
              +25*np.sin(2*np.pi*(x+y)/(period*1.1)),0,255).astype(np.uint8)
    return Image.fromarray(a).convert('RGB')


class CorroboratedIdentityTests(unittest.TestCase):
    def test_exact_identity_with_close_alternative_and_small_photometric_noise(self):
        ref=identity_texture()
        # Verify this is the specific reject recovered by the new narrow gate.
        with patch("reader.alignment._corroborated_identity",return_value=False):
            prior=align_reference(ref,ref.copy(),variable_rects=(VARIABLE,))
        self.assertEqual(prior.reason,"ambiguous_static_match")
        self.assertGreaterEqual(prior.correlation,.999)
        self.assertGreaterEqual(prior.correlation-prior.runner_up,.04)
        self.assertLess(prior.correlation-prior.runner_up,.055)
        obs=Image.fromarray(np.clip(np.asarray(ref,dtype=np.int16)+4,0,255).astype(np.uint8))
        for image in (ref.copy(),obs):
            res=align_reference(ref,image,variable_rects=(VARIABLE,))
            self.assertTrue(res.accepted,res);self.assertEqual((res.dx,res.dy,res.clockwise_degrees),(0,0,0))

    def test_bounded_common_brightness_drift_only_at_identity(self):
        ref=identity_texture()
        for change in (-9,9):
            obs=Image.fromarray(np.clip(np.asarray(ref,dtype=np.int16)+change,0,255).astype(np.uint8))
            res=align_reference(ref,obs,variable_rects=(VARIABLE,))
            self.assertTrue(res.accepted,res)
            self.assertEqual((res.dx,res.dy,res.clockwise_degrees),(0,0,0))
            with patch("reader.alignment._corroborated_identity",return_value=False):
                self.assertEqual(align_reference(ref,obs,variable_rects=(VARIABLE,)).reason,
                                 "ambiguous_static_match")
        for change in (-20,20):
            obs=Image.fromarray(np.clip(np.asarray(ref,dtype=np.int16)+change,0,255).astype(np.uint8))
            self.assertFalse(align_reference(ref,obs,variable_rects=(VARIABLE,)).accepted)

    def test_normalization_is_one_global_offset_and_cannot_mask_local_damage(self):
        from reader.alignment import _corroborated_identity,_prepare_alignment_reference
        ref=identity_texture();prepared=_prepare_alignment_reference(ref,(VARIABLE,))
        original=np.asarray(ref.resize((prepared.w,prepared.h),Image.Resampling.BILINEAR)
            .convert('L').filter(ImageFilter.GaussianBlur(.35))).reshape(-1).copy()
        def delta(assign):
            pixels=original.copy()
            for x,y,v,q in prepared.samples:pixels[y*prepared.w+x]=min(255,max(0,v+assign(q)))
            return pixels
        def verify(pixels):return _corroborated_identity(prepared,pixels,(0,0,0),.9998,.951)
        self.assertTrue(verify(delta(lambda _:11)))
        self.assertFalse(verify(delta(lambda _:16)))
        self.assertFalse(verify(delta(lambda q:11 if q%2 else -11)))
        self.assertFalse(verify(delta(lambda q:11 if q<3 else 0)))
        self.assertFalse(verify(delta(lambda q:11 if q<3 else -8)))
        # A weak regional ramp otherwise satisfies global residual limits.
        self.assertFalse(verify(delta(lambda q:7 if q<2 else 11)))
        self.assertTrue(verify(delta(lambda q:8 if q<2 else 10)))
        pixels=delta(lambda _:9)
        # Sparse bounded codec/local sensor residual is allowed, but a
        # cluster in one quadrant or an extreme raw residual is not.
        samples=[(x,y,v,q) for x,y,v,q in prepared.samples if q==0 and 30<=v<=220]
        x,y,v,_=samples[0];pixels[y*prepared.w+x]=v-3
        self.assertTrue(verify(pixels))
        for x,y,v,_ in samples[:4]:pixels[y*prepared.w+x]=v-3
        self.assertFalse(verify(pixels))
        # Two allowed-by-count residuals in one quadrant are acceptable only
        # when spatially separated, not a local cluster.
        pair=next((a,b) for i,a in enumerate(samples) for b in samples[i+1:]
                  if (a[0]-b[0])**2+(a[1]-b[1])**2<=36)
        separated=next((a,b) for i,a in enumerate(samples) for b in samples[i+1:]
                       if (a[0]-b[0])**2+(a[1]-b[1])**2>100)
        for points,expected in ((pair,False),(separated,True)):
            pixels=delta(lambda _:9)
            for x,y,v,_ in points:pixels[y*prepared.w+x]=v-3
            self.assertEqual(verify(pixels),expected)
        pixels=delta(lambda _:9)
        x,y,v,_=prepared.samples[0];pixels[y*prepared.w+x]=0 if v>128 else 255
        self.assertFalse(verify(pixels))

    def test_no_exception_for_large_absolute_residual_or_local_occlusion(self):
        ref=identity_texture()
        bright=Image.fromarray(np.clip(np.asarray(ref,dtype=np.int16)+20,0,255).astype(np.uint8))
        res=align_reference(ref,bright,variable_rects=(VARIABLE,))
        self.assertFalse(res.accepted,res)
        damaged=ref.copy();dr=ImageDraw.Draw(damaged);dr.rectangle((32,32,89,80),fill=(160,160,160))
        result=align_reference(ref,damaged,variable_rects=(VARIABLE,))
        # New exception must not change the original decision on this case.
        with patch("reader.alignment._corroborated_identity",return_value=False):
            prior=align_reference(ref,damaged,variable_rects=(VARIABLE,))
        self.assertEqual(result,prior)

    def test_no_exception_for_nonzero_transform_or_repeated_patterns(self):
        ref=identity_texture()
        for candidate in (moved(ref,dx=3),moved(ref,dy=-3),moved(ref,angle=1),moved(ref,dx=20)):
            res=align_reference(ref,candidate,variable_rects=(VARIABLE,))
            with patch("reader.alignment._corroborated_identity",return_value=False):
                prior=align_reference(ref,candidate,variable_rects=(VARIABLE,))
            self.assertEqual(res,prior)
        repeating=Image.new("RGB",(320,240),"white")
        drawer=ImageDraw.Draw(repeating)
        for x in range(0,320,6):
            for y in range(0,240,6):drawer.rectangle((x,y,x+2,y+2),fill="black")
        res=align_reference(repeating,repeating.copy(),variable_rects=(VARIABLE,))
        self.assertFalse(res.accepted,res)

    def test_near_identical_global_match_alone_is_not_enough(self):
        from reader.alignment import _corroborated_identity,_prepare_alignment_reference
        ref=identity_texture();prepared=_prepare_alignment_reference(ref,(VARIABLE,))
        pixels=np.asarray(ref.resize((prepared.w,prepared.h),Image.Resampling.BILINEAR)
            .convert('L').filter(ImageFilter.GaussianBlur(.35))).reshape(-1).copy()
        self.assertTrue(_corroborated_identity(prepared,pixels,(0,0,0),.9998,.951))
        for best,ncc,second in [((0,0,.5),1.,.951),((1,0,0),1.,.951),((0,0,0),.9989,.951),((0,0,0),1.,.961),((0,0,0),.999,.960)]:
            self.assertFalse(_corroborated_identity(prepared,pixels,best,ncc,second))
        x,y,v,q=prepared.samples[0]
        pixels[y*prepared.w+x]=0 if v>128 else 255
        self.assertFalse(_corroborated_identity(prepared,pixels,(0,0,0),.9998,.951))


class NativeIdentityPatchTests(unittest.TestCase):
    def test_reflection_still_needs_geometry_and_cannot_hide_motion(self):
        from reader.alignment import _prepare_alignment_reference,_patch_corrob_identity
        ref=frame(7141)
        reflected=ref.copy()
        ImageDraw.Draw(reflected).ellipse((475,356,499,380),fill=(191,191,191))
        prepared=_prepare_alignment_reference(ref,(VARIABLE,))
        def corroborates(im):
            reduced=np.asarray(im.resize((prepared.w,prepared.h),Image.Resampling.BILINEAR)
                .convert("L").filter(ImageFilter.GaussianBlur(.35))).reshape(-1)
            return _patch_corrob_identity(prepared,im,reduced,(0,0,0),.999,.951)
        self.assertTrue(corroborates(ref))
        self.assertTrue(corroborates(reflected))
        for dx,dy in ((3,0),(0,-3)):
            shifted=moved(reflected,dx=dx,dy=dy)
            self.assertFalse(corroborates(shifted))
            result=align_reference(ref,shifted,variable_rects=(VARIABLE,))
            self.assertTrue(result.accepted,result)
            self.assertEqual((result.dx,result.dy),(dx,dy))
        too_bright=Image.fromarray(np.clip(np.asarray(ref,dtype=np.int16)+22,0,255).astype(np.uint8))
        self.assertFalse(corroborates(too_bright))


class AlignmentTests(unittest.TestCase):
    def test_small_translation_recovers_reference_transform(self):
        ref=frame()
        result=align_reference(ref,moved(ref,dx=5,dy=-3),variable_rects=(VARIABLE,))
        self.assertTrue(result.accepted,result)
        self.assertAlmostEqual(result.dx,5,delta=2)
        self.assertAlmostEqual(result.dy,-3,delta=2)
        self.assertAlmostEqual(result.clockwise_degrees,0,delta=1)

    def test_small_clockwise_rotation_and_variable_content(self):
        ref=frame()
        current=ref.copy();ImageDraw.Draw(current).rectangle((240,170,399,309),fill=(230,75,25))
        result=align_reference(ref,moved(current,dx=-4,dy=2,angle=1.5),variable_rects=(VARIABLE,))
        self.assertTrue(result.accepted,result)
        self.assertAlmostEqual(result.dx,-4,delta=2)
        self.assertAlmostEqual(result.dy,2,delta=2)
        self.assertAlmostEqual(result.clockwise_degrees,1.5,delta=.75)
        self.assertEqual(ref.getpixel((250,180)),(30,30,30))

    def test_excessive_translation_and_rotation_rejected(self):
        ref=frame()
        for candidate in (moved(ref,dx=20,dy=0),moved(ref,angle=4),moved(ref,dx=100)):
            with self.subTest(candidate=candidate):
                result=align_reference(ref,candidate,variable_rects=(VARIABLE,))
                self.assertFalse(result.accepted,result)

    def test_flat_and_wrong_camera_rejected(self):
        ref=frame()
        flat=Image.new("RGB",ref.size,(180,180,180))
        self.assertFalse(align_reference(flat,flat,variable_rects=(VARIABLE,)).accepted)
        self.assertFalse(align_reference(ref,frame(222),variable_rects=(VARIABLE,)).accepted)

    def test_repeated_pattern_has_ambiguous_motion(self):
        ref=Image.new("RGB",(640,480),"white");d=ImageDraw.Draw(ref)
        for x in range(0,640,12):
            for y in range(0,480,12):
                d.rectangle((x,y,x+5,y+5),fill="black")
        result=align_reference(ref,ref.copy(),variable_rects=(VARIABLE,))
        self.assertFalse(result.accepted,result)

    def test_glare_and_missing_overlap_fail(self):
        ref=frame();observation=ref.copy()
        ImageDraw.Draw(observation).rectangle((0,0,320,480),fill="white")
        self.assertFalse(align_reference(ref,observation,variable_rects=(VARIABLE,)).accepted)
        self.assertFalse(align_reference(ref,ref,variable_rects=((0,0,120000,100000),)).accepted)

    def test_no_mask_and_canvas_mismatch(self):
        ref=frame()
        self.assertFalse(align_reference(ref,ref,variable_rects=()).accepted)
        self.assertFalse(align_reference(ref,ref.resize((641,480)),variable_rects=(VARIABLE,)).accepted)

    def test_partial_localized_glare_rejected(self):
        ref=frame()
        current=ref.copy();ImageDraw.Draw(current).rectangle((345,305,635,475),fill=(255,255,255))
        self.assertFalse(align_reference(ref,current,variable_rects=(VARIABLE,)).accepted)
