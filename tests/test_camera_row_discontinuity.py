"""Synthetic camera row corruption and a bounded real capture replacement."""
import io
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import numpy as np
from PIL import Image

from reader.images import verify_jpeg, likely_camera_row_discontinuity
from reader.scheduler import AttemptContext, AttemptFailure
from reader.scheduler_runtime import AcquisitionRuntime, WindowDiagnosticVision
from reader.store import Store
from reader.reading_store import ReadingStore
from test_alignment import frame,moved
from test_scheduler_runtime import VirtualUtcClock
from test_window_scheduler_runtime import DIGITS,METER,SOURCE,OP


def jpeg(im):
    stream=io.BytesIO()
    im.save(stream,"JPEG",quality=95)
    return verify_jpeg(stream.getvalue())


def damaged(im):
    pixels=np.asarray(im,dtype=np.int16).copy()
    pixels[265:]=np.clip(pixels[265:]-100,0,255)
    return Image.fromarray(pixels.astype(np.uint8))


class RowDiscontinuityTests(unittest.TestCase):
    def test_decodable_bad_row_and_ordinary_images(self):
        image=frame(7141);ref=jpeg(image)
        self.assertTrue(likely_camera_row_discontinuity(ref,jpeg(damaged(image))))
        bright=Image.fromarray(np.clip(np.asarray(image,dtype=np.int16)+35,0,255).astype(np.uint8))
        for normal in (image,bright,moved(image,dx=3),moved(image,angle=1.5)):
            self.assertFalse(likely_camera_row_discontinuity(ref,jpeg(normal)))


class CaptureReplacementTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/"db.sqlite3");self.store.initialize()
        self.store.create_source(SOURCE,"Synthetic","http://192.168.10.2/image",None,None)
        self.image=frame(7141);self.ref=jpeg(self.image);self.bad=jpeg(damaged(self.image))
        self.good=jpeg(moved(self.image,dx=1))
        self.store.create_setup(METER,"Synthetic",SOURCE,0,self.ref,
            {"quarter_turns":0,"fine_millidegrees":0},DIGITS,[],{**OP,"enabled":False})
        cfg=self.store.get_configuration(METER)
        self.store.patch_configuration(METER,cfg["revision"],"operation",
              {"operation":OP,"confirm_baseline":False})
        self.readings=ReadingStore(self.store);self.readings.initialize()
        self.clock=VirtualUtcClock()

    async def capture(self,inputs):
        calls=[]
        async def camera(_):
            calls.append(len(calls));self.clock.advance(.1);return inputs[len(calls)-1]
        runtime=AcquisitionRuntime(self.store,self.readings,capture=camera,
             recognize=WindowDiagnosticVision(None),clock=self.clock,sample=self.clock.sample)
        cfg=self.store.get_configuration(METER);plan=runtime._plan(cfg)
        self.assertTrue(plan.eligible)
        context=AttemptContext(plan,1,0,self.clock.now())
        context=replace(context,prepared=await runtime.prepare(context))
        return runtime,context,calls

    async def test_one_bad_frame_is_replaced_without_a_sequence(self):
        runtime,ctx,calls=await self.capture([self.bad,self.good])
        result=await runtime.capture(ctx,0)
        self.assertEqual(len(calls),2)
        self.assertEqual(result.payload.image.digest,self.good.digest)
        self.assertEqual(result.payload.sequence,runtime._prepared(ctx).fence.first_sequence)

    async def test_two_bad_frames_fail_without_third_request(self):
        runtime,ctx,calls=await self.capture([self.bad,self.bad,self.good])
        with self.assertRaises(AttemptFailure) as result:
            await runtime.capture(ctx,0)
        self.assertEqual(result.exception.reason,"image_invalid")
        self.assertEqual(len(calls),2)

    async def test_good_frame_does_not_retry(self):
        runtime,ctx,calls=await self.capture([self.good])
        result=await runtime.capture(ctx,0)
        self.assertEqual(len(calls),1)
        self.assertEqual(result.payload.image.digest,self.good.digest)
