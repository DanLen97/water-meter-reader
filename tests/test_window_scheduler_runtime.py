"""Selected local window model through real scheduled acquisition, synthetic only."""
import base64
import io
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from PIL import Image,ImageDraw
from fastapi.testclient import TestClient
from reader import phase_runtime,scheduler_runtime
from reader.app import create_app
from reader.alignment import AlignmentResult
from reader.images import verify_jpeg
from reader.mqtt_settings import MqttSettingsStore
from reader.mqtt_runtime import publication_snapshot
from reader.reading_store import ReadingStore
from reader.store import Store
from reader.scheduler_runtime import ClockSample,WindowDiagnosticVision
from test_alignment import frame,moved
from test_window_model import SyntheticSession,model,three_digits
from test_recognition_diagnostic_api import CandidateEngine

DIGITS=[{"id":f"digit-{i}","rect":{"x":250000+i*112500,"y":200000,
          "width":100000,"height":200000},"exponent":2-i} for i in range(3)]
METER="12345678-1000-4000-8000-000000000001"
SOURCE="12345678-1000-4000-8000-000000000002"
OP={"interval_seconds":300,"frames_per_attempt":3,"retry_count":0,"ha_included":True,
    "baseline_m3":"0","max_rate_m3_per_hour":"360","enabled":True}


def synthetic(n=0):
    im=frame();d=ImageDraw.Draw(im)
    # The whole window, including gaps, really changes. Static texture remains
    # outside the bounding strip, so registration must not use a wheel gap.
    d.rectangle((160,96,367,191),fill=(160+n*10,170,180))
    for i in range(3):
        x=160+i*72
        d.line([(x+12,110),(x+50,110),(x+18,172)],fill="black",width=5)
    if n:im=moved(im,dx=n,dy=-n)
    out=io.BytesIO();im.save(out,"JPEG",quality=95)
    return verify_jpeg(out.getvalue())


class WindowSchedulerTests(unittest.TestCase):
    def test_adapter_full_real_strip_raw_overlay_and_failure_never_contribute(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/"db.sqlite3");store.initialize()
            store.create_source(SOURCE,"Synthetic","http://192.168.10.2/image",None,None)
            ref=synthetic();obs=synthetic(1)
            config=store.create_setup(METER,"Synthetic",SOURCE,0,ref,
                    {"quarter_turns":0,"fine_millidegrees":0},DIGITS,[],OP)
            readings=ReadingStore(store);fence=readings.prepare(METER,config["revision"],3)
            session=SyntheticSession();vision=WindowDiagnosticVision(model(session))
            with patch("reader.phase_runtime.align_reference",wraps=phase_runtime.align_reference) as align,patch(
                    "reader.scheduler_runtime._diagnostic_overlay",wraps=scheduler_runtime._diagnostic_overlay) as overlay:
                evidence=vision(ref,obs,config,fence=fence,deadline=time.monotonic()+15)
                self.assertEqual(align.call_args.kwargs["variable_rects"],((250000,200000,325000,200000),))
                self.assertEqual(session.calls,2) # single whole strip inference plus startup
                self.assertEqual(overlay.call_args.kwargs["raw_digits"],{"digit-0":7,"digit-1":9,"digit-2":2})
                self.assertIsNotNone(evidence.overlay)
                self.assertIsNone(evidence.alignment_ppm);self.assertIs(evidence.carry_coherent,False)
                self.assertTrue(all(r.contribution_ml is None and r.confidence_ppm is None and r.status=="unknown"
                                    for r in evidence.regions))
                session.bad_output="nan"
                failed=vision(ref,obs,config,fence=fence,deadline=time.monotonic()+15)
                self.assertEqual(session.calls,3)
                self.assertEqual(overlay.call_args.kwargs["raw_digits"],{"digit-0":None,"digit-1":None,"digit-2":None})
                self.assertIsNone(failed.alignment_ppm);self.assertIs(failed.carry_coherent,False)
                self.assertTrue(all(r.contribution_ml is None for r in failed.regions))
                with patch("reader.phase_runtime.align_reference",return_value=AlignmentResult(False,"weak_static_match")):
                    rejected=vision(ref,obs,config,fence=fence,deadline=time.monotonic()+15)
                self.assertEqual(session.calls,3) # no inference/fallback for invalid alignment
                self.assertIsNone(overlay.call_args.args[1]) # no invented boxes/registration
                self.assertTrue(all(r.contribution_ml is None for r in rejected.regions))

    def test_app_selected_window_runs_every_frame_and_never_accepts_or_publishes(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"db.sqlite3";calls=[];session=SyntheticSession();stock=CandidateEngine()
            captures=[synthetic(i) for i in range(3)]
            async def capture(source):
                calls.append(source["id"])
                return captures[len(calls)-1]
            selected=model(session)
            with patch("reader.app.configured_window_model",return_value=selected) as configure, TestClient(
                    create_app(db,digit_engine=stock,scheduled_capture=capture,scheduled_sample=lambda:ClockSample(
                        time.time_ns()//1_000_000+10000,time.monotonic(),True)),
                    base_url="http://localhost") as client:
                configure.assert_called_once()
                self.assertEqual(client.get("/api/v1/recognition-engine").json()["phase"],
                                 {"available":True,"model_id":selected.model_id,"diagnostic_only":True})
                source=client.post("/api/v1/sources",json={"name":"Synthetic source","url":"http://192.168.10.2/image"}).json()
                setup=three_digits();setup.update(source_id=source["id"],source_revision=source["revision"],
                        digits=DIGITS,reference_jpeg_base64=base64.b64encode(captures[0].data).decode(),
                        operation={**OP,"enabled":False})
                created=client.post("/api/v1/meters/setup",json=setup)
                self.assertEqual(created.status_code,201,created.text)
                cfg=created.json();meter_id=cfg["id"];path=f"/api/v1/meters/{meter_id}"
                enabled=client.patch(path+"/configuration",json={"expected_revision":cfg["revision"],"step":"operation",
                                 "operation":OP,"confirm_baseline":False})
                self.assertEqual(enabled.status_code,200,enabled.text)
                deadline=time.monotonic()+15
                while time.monotonic()<deadline:
                    overview=client.get(path+"/reading").json()
                    if overview["latest_attempt"] is not None:break
                    time.sleep(.025)
                else:self.fail("No synthetic window diagnostic attempt")
                self.assertEqual(len(calls),3);self.assertEqual(session.calls,4);self.assertEqual(stock.calls,0)
                self.assertIsNone(overview["last_accepted"])
                attempt=overview["latest_attempt"]
                self.assertEqual(attempt["status"],"rejected");self.assertTrue(attempt["has_diagnostic"])
                result=client.get(path+f"/attempts/{attempt['observation_id']}/diagnostic/overlay")
                self.assertEqual(result.status_code,200)
                self.assertEqual(result.headers["content-type"],"image/jpeg")
                with Image.open(io.BytesIO(result.content)) as overlay:
                    self.assertEqual(overlay.format,"JPEG")
            self.assertFalse(selected.available)
            # Even a hypothetical external qualification cannot manufacture a
            # publication from the rejected diagnostics: no durable accepted row.
            self.assertEqual(ReadingStore(Store(db)).history(meter_id),[])
            settings=MqttSettingsStore(db);settings.patch(0,{"url":"mqtt://192.168.1.20","enabled":True})
            _,snapshot=publication_snapshot(settings,lambda _:True)
            output=next(m for m in snapshot.meters if m.meter_id==meter_id)
            self.assertIs(output.publication_allowed,False)
            self.assertIsNone(output.latest_accepted)
