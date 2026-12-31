"""Test thin visible wheel borders with generated JPEGs, never physical photos."""
import base64
import hashlib
import io
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFilter

from reader.app import create_app
from reader.images import verify_jpeg
from reader.vision import build_proposal
from test_calibration_api import setup_body


def meter_face(gap=1, *, red=False, holdout=False):
    """Known wheel rectangles; unrelated synthetic layouts for holdout."""
    if holdout:
        w,h,count,ww,hh=(930,650,6,36,64)
        bg=(182,194,203); dark=(39,35,37); light=(229,236,231)
        digits="906213"; cy=205; x=240
    else:
        w,h,count,ww,hh=(960,720,8,30,70)
        bg=(190,192,185); dark=(30,31,34); light=(235,235,222)
        digits="12345678"; cy=270; x=(w-(count*ww+(count-1)*gap))//2
    image=Image.new("RGB",(w,h),(64,68,67)); draw=ImageDraw.Draw(image)
    draw.ellipse((140,35,w-140,h-35),fill=bg,outline=(95,101,96),width=10)
    right=x+count*ww+(count-1)*gap
    draw.rounded_rectangle((x-8,cy-7,right+8,cy+hh+7),radius=6,fill=dark)
    target=[]
    for i,digit in enumerate(digits):
        a=x+i*(ww+gap)
        reversed_color=red and i>=count-3
        background=(152,24,28) if reversed_color else light
        foreground=light if reversed_color else ((23,21,26) if i<count-3 else (167,22,32))
        draw.rectangle((a,cy,a+ww-1,cy+hh-1),fill=background)
        draw.text((a+3,cy+12),digit,font_size=44 if not holdout else 39,fill=foreground)
        target.append((a,cy,a+ww,cy+hh))
    draw.text((420,cy-85),"Mechanical meter",fill=(50,50,45),font_size=22)
    draw.text((445,cy+hh+30),"m3",fill=(50,50,45),font_size=18)
    image=image.filter(ImageFilter.GaussianBlur(.35 if not holdout else .5))
    stream=io.BytesIO()
    image.save(stream,"JPEG",quality=90 if not holdout else 87)
    return stream.getvalue(),target


def decoded_digits(batch):
    return [r for r in batch["regions"] if r["kind"]=="digit"]


def orientation(angle):
    return {"quarter_turns":0,"fine_millidegrees":angle}


class ThinBoundaryTests(unittest.TestCase):
    def assert_row(self,batch,count):
        digits=decoded_digits(batch)
        self.assertEqual(len(digits),count,batch)
        self.assertTrue(all(not r["confirmed"] for r in digits))
        self.assertIn(batch["status"],("provisional","partial_or_unknown"))
        self.assertTrue(all(a["rect"]["x"]+a["rect"]["width"]<=b["rect"]["x"]
                            for a,b in zip(digits,digits[1:])))
        return digits

    def test_thin_visible_separators_recover_eight_at_fine_rotation(self):
        raw,truth=meter_face()
        image=verify_jpeg(raw)
        for angle in (0,2500):
            with self.subTest(angle=angle):
                batch=build_proposal(image,orientation(angle),None,None)
                found=self.assert_row(batch,8)
                self.assertEqual(batch["status"],"partial_or_unknown")
                self.assertIn("fine_digit_boundaries",batch["reasons"])
                if angle==0:
                    for region,(x,y,r,b) in zip(found,truth):
                        box=region["rect"]
                        observed=(box["x"]*image.width/1e6,box["y"]*image.height/1e6,
                                  (box["x"]+box["width"])*image.width/1e6,
                                  (box["y"]+box["height"])*image.height/1e6)
                        self.assertTrue(all(abs(a-z)<=3 for a,z in zip(observed,(x,y,r,b))),observed)

    def test_holdout_six_colored_wheels_not_assumed_count(self):
        raw,_=meter_face(3,red=True,holdout=True)
        image=verify_jpeg(raw)
        for angle in (-2000,0,1800):
            with self.subTest(angle=angle):
                self.assert_row(build_proposal(image,orientation(angle),None,None),6)

    def test_unseparated_band_not_guessed(self):
        raw,_=meter_face(0)
        batch=build_proposal(verify_jpeg(raw),orientation(0),None,None)
        self.assertEqual(decoded_digits(batch),[])
        self.assertEqual(batch["status"],"manual")
        self.assertIn("digit_row_unknown",batch["reasons"])

    def test_two_thin_rows_never_select_one_arbitrarily(self):
        raw,_=meter_face()
        image=Image.open(io.BytesIO(raw)).convert("RGB")
        image.paste(image.crop((340,255,620,350)),(340,420))
        stream=io.BytesIO();image.save(stream,"JPEG",quality=96)
        batch=build_proposal(verify_jpeg(stream.getvalue()),orientation(0),None,None)
        self.assertEqual(decoded_digits(batch),[])
        self.assertIn("fine_digit_rows_ambiguous",batch["reasons"])

    def test_fine_ambiguity_clears_coarse_winner_and_keeps_separate_dial(self):
        for gap in (5,8,12):
            for with_dial in (False,True):
                with self.subTest(gap=gap,with_dial=with_dial):
                    image=Image.new("RGB",(960,720),(190,190,190))
                    draw=ImageDraw.Draw(image)
                    # Coarse sees only the widely separated upper row; the
                    # fine pass independently observes the narrow second row.
                    for y,g in ((230,gap),(420,1)):
                        x=300
                        draw.rectangle((x-8,y-7,x+6*30+5*g+8,y+70+7),fill=(34,34,34))
                        for i in range(6):
                            a=x+i*(30+g)
                            draw.rectangle((a,y,a+29,y+69),fill=(236,236,236))
                            draw.text((a+4,y+12),str(i+1),font_size=44,fill=(25,25,25))
                    if with_dial:
                        draw.ellipse((70,70,170,170),fill=(240,240,240),outline=(20,20,20),width=7)
                        draw.line((120,120,151,95),fill=(20,20,20),width=6)
                    stream=io.BytesIO();image.save(stream,"JPEG",quality=96)
                    batch=build_proposal(verify_jpeg(stream.getvalue()),orientation(0),None,None)
                    self.assertIn("fine_digit_rows_ambiguous",batch["reasons"])
                    self.assertIn("digit_row_unknown",batch["reasons"])
                    self.assertEqual(decoded_digits(batch),[])
                    self.assertEqual(batch["status"],"partial_or_unknown" if with_dial else "manual")
                    self.assertEqual(len([r for r in batch["regions"] if r["kind"]=="dial"]),int(with_dial))
                    self.assertTrue(all(not r["confirmed"] for r in batch["regions"]))

    def test_four_round_dial_interiors_not_roller_cells(self):
        image=Image.new("RGB",(960,720),(190,190,190))
        draw=ImageDraw.Draw(image)
        for cx in (250,365,480,595):
            draw.ellipse((cx-38,240,cx+38,316),fill=(240,240,240),outline=(20,20,20),width=4)
            draw.line((cx,278,cx+24,259),fill=(20,20,20),width=4)
        stream=io.BytesIO();image.save(stream,"JPEG",quality=90)
        batch=build_proposal(verify_jpeg(stream.getvalue()),orientation(0),None,None)
        self.assertEqual(decoded_digits(batch),[])
        self.assertTrue(all(not r["confirmed"] for r in batch["regions"]))

    def test_real_api_transient_and_saved_have_same_eight_and_no_writes(self):
        raw,_=meter_face()
        with tempfile.TemporaryDirectory() as tmp, TestClient(
                create_app(Path(tmp)/"test.sqlite3",start_scheduler=False),
                base_url="http://localhost") as client:
            base=client.get("/api/v1/meters").json()
            body={"reference_jpeg_base64":base64.b64encode(raw).decode(),"orientation":orientation(2500)}
            response=client.post("/api/v1/proposals",json=body)
            self.assertEqual(response.status_code,200,response.text)
            batch=response.json()
            self.assert_row(batch,8)
            self.assertEqual(batch["reference"]["raw_digest"],hashlib.sha256(raw).hexdigest())
            self.assertEqual(client.get("/api/v1/meters").json(),base)
            config=client.post("/api/v1/meters/setup",json=setup_body(raw)).json()
            path="/api/v1/meters/"+config["id"]
            body={"expected_revision":config["revision"],"reference_digest":config["reference"]["digest"],
                  "orientation":orientation(2500)}
            saved=client.post(path+"/proposals",json=body)
            self.assertEqual(saved.status_code,200,saved.text)
            self.assertEqual(self.assert_row(saved.json(),8),decoded_digits(batch))
            self.assertEqual(client.get(path+"/configuration").json(),config)
            self.assertEqual(client.get(path+"/reference").content,raw)

