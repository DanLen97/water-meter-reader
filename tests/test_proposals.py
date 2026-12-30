"""Public proposal seam, independently authored synthetic faces only."""
import unittest
from PIL import Image,ImageDraw
from reader.proposals import ProposalReference, upright_digest, propose_regions

def synthetic_face():
    image=Image.new("RGB",(580,410),(186,186,186))
    d=ImageDraw.Draw(image)
    d.rectangle((158,83,399,145),fill=(34,34,34))
    for i in range(5):
        x=164+i*47
        d.rectangle((x,88,x+40,140),fill=(236,236,236))
        d.text((x+12,104),str(i+1),fill=(25,25,25),font_size=22)
    d.ellipse((87,256,166,335),fill=(240,240,240),outline=(20,20,20),width=4)
    d.line((126,295,150,275),fill=(20,20,20),width=4)
    return image

def propose(image,revision=1,orientation=(0,0)):
    return propose_regions(image,ProposalReference(upright_digest(image),orientation,revision,"a"*64,revision+1))

class TestProposals(unittest.TestCase):
    def test_candidate_layout_no_confirmation(self):
        image=synthetic_face()
        result=propose(image)
        digits=[r for r in result.regions if r.kind=="digit"]
        dials=[r for r in result.regions if r.kind=="dial"]
        self.assertEqual(len(digits),5)
        self.assertEqual(len(dials),1)
        self.assertTrue(all(not r.confirmed for r in result.regions))
        self.assertEqual(result.status,"provisional")
        self.assertIn("layout_not_verified",result.reasons)
        x,y,w,h=digits[0].rect
        self.assertAlmostEqual(x,282759,delta=10000)
        self.assertAlmostEqual(y,214634,delta=10000)
        self.assertAlmostEqual(w,70690,delta=10000)
        self.assertAlmostEqual(h,129268,delta=10000)
        self.assertAlmostEqual(dials[0].center[0],218103,delta=10000)
        self.assertAlmostEqual(dials[0].center[1],720732,delta=10000)

    def test_revision_and_orientation_bound_no_image_mutation(self):
        image=synthetic_face();original=image.tobytes()
        batch=propose(image,revision=19,orientation=(3,-2500))
        self.assertEqual(batch.reference.revision,19)
        self.assertEqual(batch.reference.geometry_revision,20)
        self.assertEqual(batch.reference.raw_digest,"a"*64)
        self.assertEqual(batch.reference.orientation,(3,-2500))
        self.assertEqual(image.tobytes(),original)
        with self.assertRaises(ValueError):
            propose_regions(image,ProposalReference("wrong",(0,0),1,"a"*64,2))
        # Equal pixel bytes but different dimensions are not equal geometry.
        a=Image.frombytes("RGB",(2,6),bytes(36));b=Image.frombytes("RGB",(3,4),bytes(36))
        self.assertNotEqual(upright_digest(a),upright_digest(b))

    def test_manual_blank(self):
        self.assertEqual(propose(Image.new("RGB",(480,360),(170,170,170))).regions,())
        self.assertEqual(propose(Image.new("RGB",(480,360),(170,170,170))).status,"manual")

    def test_glare_does_not_assert_layout_completeness(self):
        image=synthetic_face();ImageDraw.Draw(image).rectangle((154,75,305,155),fill="white")
        result=propose(image)
        self.assertNotEqual(result.status,"provisional")
        self.assertIn("digit_row_unknown",result.reasons)
        self.assertTrue(all(not r.confirmed for r in result.regions))

    def test_multiple_plausible_rows_abstain_digits(self):
        image=synthetic_face()
        image.paste(image.crop((150,75,410,155)),(180,160))
        result=propose(image)
        self.assertEqual([r for r in result.regions if r.kind=="digit"],[])
        self.assertIn("ambiguous_digit_rows",result.reasons)

    def test_all_rects_bounded_on_rectangular_rotated_image(self):
        image=synthetic_face().rotate(3,expand=True,fillcolor=(186,186,186),resample=Image.Resampling.BILINEAR)
        result=propose(image)
        self.assertGreater(len(result.regions),0)
        for r in result.regions:
            x,y,w,h=r.rect
            self.assertTrue(0<=x<x+w<=1000000 and 0<=y<y+h<=1000000)
            self.assertTrue(all(type(v) is int for v in r.rect))
            if r.center:
                self.assertTrue(x<r.center[0]<x+w and y<r.center[1]<y+h)

    def test_more_than_four_dial_shapes_abstain_not_guess(self):
        image=Image.new("RGB",(580,410),(186,186,186));d=ImageDraw.Draw(image)
        for cx in (65,175,285,395,505):
            d.ellipse((cx-38,180,cx+38,256),fill=(240,240,240),outline=(20,20,20),width=4)
            d.line((cx,218,cx+24,199),fill=(20,20,20),width=4)
        result=propose(image)
        self.assertEqual(result.regions,())
        self.assertIn("ambiguous_dial_count",result.reasons)

    def test_expensive_texture_abstains(self):
        image=Image.new("RGB",(640,640),"white");pixels=image.load()
        for y in range(640):
            for x in range(y%2,640,2):
                pixels[x,y]=(0,0,0)
        batch=propose(image)
        self.assertEqual(batch.status,"manual")
        self.assertEqual(batch.regions,())
        self.assertIn("too_many_components",batch.reasons)

    def test_invalid_orientation_and_revision_rejected(self):
        image=synthetic_face();digest=upright_digest(image)
        for ref in (ProposalReference(digest,(4,0),1,"a"*64,2),
                    ProposalReference(digest,(0,45001),1,"a"*64,2),
                    ProposalReference(digest,(0,0),True,"a"*64,2),
                    ProposalReference(digest,(0,0),1,"a"*64,-1),
                    ProposalReference(digest,(0,0),1,"bad",2)):
            with self.subTest(ref=ref),self.assertRaises(ValueError):
                propose_regions(image,ref)
