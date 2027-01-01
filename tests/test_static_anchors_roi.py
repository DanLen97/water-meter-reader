"""Synthetic-only regression coverage for optional ROI and alignment anchors."""
import base64
import tempfile
from pathlib import Path
import unittest
from PIL import Image,ImageDraw
from fastapi.testclient import TestClient
from reader.app import create_app
from reader.alignment import align_reference,_prepare_alignment_reference
from reader.configuration import load_state
from reader.reading_store import _calibration_identity
from reader.store import Store
from reader.images import verify_jpeg
from reader.vision import build_proposal,static_anchor_preview
from reader.v3_shadow_r3 import geometry_fingerprint
from test_alignment import frame,moved,VARIABLE
from test_calibration_api import DIGITS,DIALS,BASE_ORIENTATION,setup_body
from test_operational_provenance import DIGITS as EIGHT
from test_vision import jpeg


def rect(x,y,width,height):return dict(x=x,y=y,width=width,height=height)
ANCHORS=[rect(0,0,1000000,650000),rect(0,650000,500000,350000)]
TINY=[rect(100000,100000,10000,10000)]
MASK=tuple(tuple(r[k] for k in ('x','y','width','height')) for r in ANCHORS)


class StaticAnchorTests(unittest.TestCase):
    def test_reflection_exclusion_does_not_weaken_motion_or_invalid_mask_gates(self):
        ref=frame()
        glare=ref.copy();ImageDraw.Draw(glare).rectangle((345,335,639,479),fill='white')
        self.assertFalse(align_reference(ref,glare,variable_rects=(VARIABLE,)).accepted)
        qualified=align_reference(ref,glare,variable_rects=(VARIABLE,),static_anchors=MASK)
        self.assertTrue(qualified.accepted,qualified)
        self.assertEqual((qualified.dx,qualified.dy,qualified.clockwise_degrees),(0,0,0))
        shifted=moved(ref,dx=5,dy=-3,angle=1)
        ImageDraw.Draw(shifted).rectangle((345,335,639,479),fill='white')
        r=align_reference(ref,shifted,variable_rects=(VARIABLE,),static_anchors=MASK)
        self.assertTrue(r.accepted,r);self.assertAlmostEqual(r.dx,5,delta=2);self.assertAlmostEqual(r.dy,-3,delta=2)
        self.assertFalse(align_reference(ref,moved(ref,dx=30),variable_rects=(VARIABLE,),static_anchors=MASK).accepted)
        self.assertFalse(align_reference(ref,moved(ref,angle=3),variable_rects=(VARIABLE,),static_anchors=MASK).accepted)
        occluded=ref.copy();ImageDraw.Draw(occluded).rectangle((0,0,640,480),fill='black')
        self.assertFalse(align_reference(ref,occluded,variable_rects=(VARIABLE,),static_anchors=MASK).accepted)
        self.assertEqual(align_reference(ref,ref,variable_rects=(VARIABLE,),static_anchors=(1,)).reason,'invalid_static_anchors')
        prepared=_prepare_alignment_reference(ref,(VARIABLE,),static_anchors=MASK)
        self.assertEqual(align_reference(prepared,ref,variable_rects=(VARIABLE,)).reason,'invalid_mask')
        self.assertTrue(align_reference(prepared,ref,variable_rects=(VARIABLE,),static_anchors=MASK).accepted)

    def test_reference_preview_reports_texture_not_measurement(self):
        image=verify_jpeg(jpeg(frame()))
        self.assertTrue(static_anchor_preview(image,BASE_ORIENTATION,DIGITS,DIALS,ANCHORS,probe=True)['ready'])
        self.assertFalse(static_anchor_preview(image,BASE_ORIENTATION,DIGITS,DIALS,TINY,probe=True)['ready'])

    def test_explicit_anchor_geometry_revision_binds_calibration_not_crop_model(self):
        # Crop-model fingerprints remain unchanged by the registration inclusion
        # mask, but every operational eligibility fence includes its revision.
        spec={'reference':{'digest':'b'*64,'width':384,'height':96},'orientation':BASE_ORIENTATION,'digits':EIGHT,'dials':[],'calibration_status':'confirmed','geometry_revision':1,'confirmed_geometry_revision':1}
        self.assertEqual(geometry_fingerprint(spec),geometry_fingerprint({**spec,'static_anchors':ANCHORS}))
        state={'geometry_revision':1,'orientation':BASE_ORIENTATION,'digits':EIGHT,'dials':[],'calibration_status':'confirmed','geometry_revision':1,'confirmed_geometry_revision':1}
        old=_calibration_identity('meter','source',state,spec['reference'])
        self.assertNotEqual(old,_calibration_identity('meter','source',{**state,'geometry_revision':2,'static_anchors':ANCHORS},spec['reference']))
        self.assertNotEqual(old,_calibration_identity('meter','source',{**state,'static_anchors':ANCHORS},spec['reference']))


class RoiApiTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.db=Path(tmp.name)/'synthetic.sqlite3'

    def test_flat_roi_is_explicit_equal_grid_not_detection_and_stays_unconfirmed(self):
        im=verify_jpeg(jpeg(Image.new('RGB',(640,480),'gray')))
        roi=rect(100000,200000,800000,200000)
        batch=build_proposal(im,BASE_ORIENTATION,None,None,digit_roi=roi,wheel_count=8)
        self.assertEqual(batch['status'],'partial_or_unknown')
        self.assertIn('assisted_equal_grid',batch['reasons'])
        self.assertEqual(len(batch['regions']),8)
        self.assertTrue(all(r['structure_score']==0 and r['confirmed'] is False for r in batch['regions']))
        self.assertEqual(len({r['rect']['height'] for r in batch['regions']}),1)
        self.assertTrue(all(a['rect']['x']+a['rect']['width']<=b['rect']['x'] for a,b in zip(batch['regions'],batch['regions'][1:])))
        self.assertEqual(build_proposal(im,BASE_ORIENTATION,None,None)['regions'],[])
        with TestClient(create_app(self.db),base_url='http://localhost') as client:
            body={'reference_jpeg_base64':base64.b64encode(im.data).decode(),'orientation':BASE_ORIENTATION,'digit_roi':roi,'wheel_count':8}
            before=client.get('/api/v1/meters').json()
            result=client.post('/api/v1/proposals',json=body)
            self.assertEqual(result.status_code,200,result.text);self.assertEqual(result.json()['reference']['digit_roi'],roi)
            self.assertEqual(client.get('/api/v1/meters').json(),before)
            for broken in ({**body,'wheel_count':True},{**body,'wheel_count':99},{**body,'digit_roi':rect(900000,0,500000,100000)},{**body,'digit_roi':None}):
                self.assertEqual(client.post('/api/v1/proposals',json=broken).status_code,422)

    def test_preview_patch_confirmation_portable_and_orientation_reset(self):
        raw=jpeg(frame());store=Store(self.db)
        with TestClient(create_app(self.db),base_url='http://localhost') as client:
            camera=client.post('/api/v1/sources',json={'name':'Synthetic camera','url':'http://192.168.10.2/image'})
            self.assertEqual(camera.status_code,201,camera.text);source=camera.json()
            setup=setup_body(raw,source_id=source['id'],source_revision=source['revision'])
            created=client.post('/api/v1/meters/setup',json=setup);self.assertEqual(created.status_code,201,created.text);old=created.json()
            self.assertNotIn('static_anchors',old)
            path='/api/v1/meters/'+old['id'];payload={'expected_revision':old['revision'],'reference_digest':old['reference']['digest'],'orientation':old['orientation']}
            valid=client.post(path+'/proposals',json={**payload,'anchor_preview':{'digits':old['digits'],'dials':old['dials'],'static_anchors':ANCHORS}})
            self.assertEqual(valid.status_code,200,valid.text);self.assertTrue(valid.json()['anchor_preview']['ready'])
            self.assertEqual(client.get(path+'/configuration').json(),old)
            body={'expected_revision':old['revision'],'step':'static_anchors','static_anchors':TINY}
            bad=client.patch(path+'/configuration',json=body);self.assertEqual(bad.status_code,422,bad.text)
            self.assertEqual(client.get(path+'/configuration').json(),old)
            response=client.patch(path+'/configuration',json={**body,'static_anchors':ANCHORS})
            self.assertEqual(response.status_code,200,response.text);new=response.json()
            self.assertEqual(new['static_anchors'],ANCHORS);self.assertEqual(new['geometry_revision'],old['geometry_revision']+1)
            self.assertEqual(new['calibration_status'],'needs_confirmation');self.assertFalse(new['operation']['enabled'])
            self.assertEqual(client.post(path+'/proposals',json={**payload,'anchor_preview':{'digits':old['digits'],'dials':old['dials'],'static_anchors':ANCHORS}}).status_code,409)
            confirmed=client.post(path+'/configuration/confirm',json={'expected_revision':new['revision'],'reference_digest':new['reference']['digest']})
            self.assertEqual(confirmed.status_code,200,confirmed.text);new=confirmed.json()
            self.assertEqual(new['calibration_status'],'confirmed')
            portable=client.get(path+'/portable').json();self.assertEqual(portable['static_anchors'],ANCHORS)
            preview=client.post('/api/v1/meters/import/preview',json=portable);self.assertEqual(preview.status_code,200,preview.text)
            imported=client.post('/api/v1/meters/import',json={**portable,'review_token':preview.json()['review_token'],'confirm_new':True,'acknowledge_conflicts':True,'credentials':None})
            self.assertEqual(imported.status_code,201,imported.text);self.assertEqual(imported.json()['static_anchors'],ANCHORS)
            rotated=client.patch(path+'/configuration',json={'expected_revision':new['revision'],'step':'reference','orientation':{'quarter_turns':0,'fine_millidegrees':1000}})
            self.assertEqual(rotated.status_code,200,rotated.text);self.assertNotIn('static_anchors',rotated.json())
