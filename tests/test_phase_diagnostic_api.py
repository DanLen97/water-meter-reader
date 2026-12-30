"""Optional phase diagnostic HTTP entry point, synthetic saved reference only."""
import math
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from reader.app import create_app
from reader.wheel_phase import PhaseEngineUnavailable
from test_recognition_diagnostic_api import CandidateEngine, setup_body


class PhaseFixture:
    def __init__(self, unavailable=False):
        self.calls=0
        self.unavailable=unavailable

    def infer(self,cell,context):
        self.calls+=1
        assert context.crop((cell.width//2,0,cell.width//2+cell.width,cell.height)).tobytes()==cell.tobytes()
        if self.unavailable:
            raise PhaseEngineUnavailable("fixture unavailable")
        return tuple(math.log({94:.55,95:.31,96:.04}.get(i,1e-12)) for i in range(100))


class PhaseDiagnosticApiTests(unittest.TestCase):
    def test_default_phase_exposes_experimental_adjacent_pair_not_integer_or_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            stock=CandidateEngine();phase=PhaseFixture()
            with TestClient(create_app(Path(tmp)/"db.sqlite3",digit_engine=stock,phase_engine=phase),
                            base_url="http://localhost") as client:
                created=client.post("/api/v1/meters/setup",json=setup_body())
                self.assertEqual(created.status_code,201,created.text)
                config=created.json();path=f"/api/v1/meters/{config['id']}/configuration"
                body={"expected_revision":config["revision"],"reference_digest":config["reference"]["digest"]}
                r=client.post(path+"/test-recognition",json=body)
                self.assertEqual(r.status_code,200,r.text)
                result=r.json();self.assertEqual(result["engine"],"phase")
                row=result["regions"][0];self.assertEqual(row["status"],"uncertain")
                self.assertIsNone(row["candidate"]);self.assertIsNone(row["raw_candidate"])
                self.assertIsNone(row["polarity"]);self.assertTrue(row["crop_jpeg_base64"])
                self.assertEqual(row["phase"]["raw_phase_tenth"],94)
                self.assertEqual(row["phase"]["experimental_adjacent"],[9,0])
                self.assertIsNone(row["phase"]["adjacent"])
                self.assertAlmostEqual(row["phase"]["group_mass"],.9)
                self.assertAlmostEqual(row["phase"]["missing_mass"],.1)
                self.assertEqual(len(row["phase"]["masses"]),100)
                self.assertEqual(stock.calls,0);self.assertEqual(phase.calls,1)
                self.assertEqual(client.get(path).json(),config)

    def test_explicit_stock_only_and_unavailable_phase_never_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            stock=CandidateEngine();phase=PhaseFixture(unavailable=True)
            with TestClient(create_app(Path(tmp)/"db.sqlite3",digit_engine=stock,phase_engine=phase),
                            base_url="http://localhost") as client:
                config=client.post("/api/v1/meters/setup",json=setup_body()).json()
                path=f"/api/v1/meters/{config['id']}/configuration"
                body={"expected_revision":config["revision"],"reference_digest":config["reference"]["digest"]}
                unavailable=client.post(path+"/test-recognition",json={**body,"engine":"phase"})
                self.assertEqual(unavailable.status_code,200)
                row=unavailable.json()["regions"][0]
                self.assertEqual(row["reason"],"phase_engine_unavailable")
                self.assertIsNone(row["candidate"]);self.assertEqual(stock.calls,0)
                self.assertEqual(phase.calls,1)
                response=client.post(path+"/test-recognition",json={**body,"engine":"stock"})
                self.assertEqual(response.status_code,200,response.text)
                row=response.json()["regions"][0]
                self.assertEqual(response.json()["engine"],"stock")
                self.assertEqual(row["candidate"],7);self.assertIsNone(row["phase"])
                self.assertEqual(stock.calls,1);self.assertEqual(phase.calls,1)
                invalid=client.post(path+"/test-recognition",json={**body,"engine":"https://wrong"})
                self.assertEqual(invalid.status_code,422)
                stale=client.post(path+"/test-recognition",json={**body,"expected_revision":body["expected_revision"]-1})
                self.assertEqual(stale.status_code,409)
                self.assertEqual(phase.calls,1);self.assertEqual(stock.calls,1)
                self.assertEqual(client.get(path).json(),config)

    def test_explicit_phase_requires_real_adjacent_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            stock=CandidateEngine();phase=PhaseFixture()
            with TestClient(create_app(Path(tmp)/"db.sqlite3",digit_engine=stock,phase_engine=phase),
                            base_url="http://localhost") as client:
                setup=setup_body();setup["digits"][0]["rect"]["x"]=0
                config=client.post("/api/v1/meters/setup",json=setup).json()
                path=f"/api/v1/meters/{config['id']}/configuration"
                r=client.post(path+"/test-recognition",json={"expected_revision":config["revision"],
                    "reference_digest":config["reference"]["digest"]})
                self.assertEqual(r.status_code,200,r.text)
                row=r.json()["regions"][0]
                self.assertEqual(row["reason"],"context_outside_reference")
                self.assertIsNone(row["phase"]["raw_phase_tenth"])
                self.assertIsNotNone(row["crop_jpeg_base64"])
                self.assertEqual(phase.calls,0);self.assertEqual(stock.calls,0)

    def test_default_no_selected_model_is_unavailable_without_stock_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            stock=CandidateEngine()
            with TestClient(create_app(Path(tmp)/"db.sqlite3",digit_engine=stock),
                            base_url="http://localhost") as client:
                config=client.post("/api/v1/meters/setup",json=setup_body()).json()
                path=f"/api/v1/meters/{config['id']}/configuration"
                body={"expected_revision":config["revision"],"reference_digest":config["reference"]["digest"]}
                response=client.post(path+"/test-recognition",json=body)
                self.assertEqual(response.status_code,200,response.text)
                row=response.json()["regions"][0]
                self.assertEqual(response.json()["engine"],"phase")
                self.assertEqual(row["status"],"unreadable")
                self.assertEqual(row["reason"],"phase_engine_unavailable")
                self.assertIsNone(row["candidate"])
                self.assertIsNone(row["confidence"])
                self.assertIsNone(row["phase"]["raw_phase_tenth"])
                self.assertIsNone(row["phase"]["masses"])
                self.assertIsNone(row["phase"]["missing_mass"])
                self.assertEqual(stock.calls,0)
                self.assertEqual(client.get(path).json(),config)
                explicit=client.post(path+"/test-recognition",json={**body,"engine":"stock"})
                self.assertEqual(explicit.status_code,200)
                self.assertEqual(explicit.json()["regions"][0]["candidate"],7)
                self.assertEqual(stock.calls,1)

    def test_slow_stored_proposal_body_obeys_same_read_deadline(self):
        import asyncio
        import httpx

        async def run():
            async def body():
                yield b'{"expected_revision":'
                # Never complete the body, even if a loaded loop wakes late.
                await asyncio.Event().wait()
            app=create_app(calibration_read_timeout_seconds=.02)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                          base_url="http://localhost") as client:
                response=await asyncio.wait_for(client.post("/api/v1/meters/00000000-0000-4000-8000-000000000001/proposals",
                    headers={"Content-Type":"application/json"},content=body()),3)
                self.assertEqual(response.status_code,408,response.text)
        asyncio.run(run())
