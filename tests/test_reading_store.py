"""Public persistence seam tests, synthetic configuration and captures only."""
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from reader.consensus import (
    Attempt, Frame, Policy, RegionEvidence, Status, evaluate_burst,
)
from reader.images import verify_jpeg
from reader.store import Store
from test_calibration_api import DIGITS, DIALS, OPERATION, BASE_ORIENTATION, reference

METER="12345678-0000-4000-8000-000000000001"
SOURCE="12345678-0000-4000-8000-000000000002"
POLICY=Policy(360_000_000,3,900_000,900_000,1000,20_000,5_000,
              24*3600*1000,1_000_000,30_000,200_000)
JPEG=verify_jpeg(reference(240,180))

class ReadingStoreTests(unittest.TestCase):
    def setUp(self):
        from reader.reading_store import ReadingStore,Retention
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store=Store(Path(temp.name)/"db.sqlite3")
        self.store.initialize()
        self.store.create_source(SOURCE,"Synthetic", "http://192.168.10.2/image",None,None)
        self.config=self.store.create_setup(METER,"Synthetic",SOURCE,0,JPEG,BASE_ORIENTATION,
                                          DIGITS,DIALS,{**OPERATION,"max_rate_m3_per_hour":"360","enabled":True})
        # Deterministic independent baseline clock, not a real observation.
        with self.store.connect() as db:
            db.execute("UPDATE manual_baseline_events SET recorded_at=? WHERE meter_id=?",
                       ("2025-01-01T00:00:00+00:00",METER))
        self.readings=ReadingStore(self.store,Retention(history_count=2,attempt_count=3,
                                    diagnostic_count=1,diagnostic_total_bytes=2*len(JPEG.data)+100))
        self.readings.initialize()

    def prepare(self,capacity=None):
        config=self.store.get_configuration(METER)
        return self.readings.prepare(METER,config["revision"],3,capacity_ml=capacity)

    def evaluate(self,fence,raws,*,wrap_sides=(None,None,None),reject=False):
        prior=fence.snapshot.confirmed
        start=max(prior.observed_at_ms,fence.snapshot.watermark.observed_at_ms)+1000
        frames=[]
        for i,raw in enumerate(raws):
            seq=fence.first_sequence+i
            frames.append(Frame(METER,fence.snapshot.calibration_revision,fence.snapshot.acquisition_revision,
                fence.capture_id(seq),seq,start+i*1000,
                (RegionEvidence("digit-one",raw//1_000_000*1_000_000,990_000,"resolved"),
                 RegionEvidence("dial-tenth",raw%1_000_000,990_000,"unknown" if reject else "resolved")),
                990_000,True,wrap_sides[i]))
        attempt=Attempt(tuple(frames),start,start+2500,True)
        return evaluate_burst(fence.snapshot,fence.layout,attempt,POLICY),attempt.completed_at_ms

    def commit(self,fence,decision,done,**kwargs):
        return self.readings.record(fence,decision,completed_at_ms=done,lease_check=kwargs.pop("lease_check",lambda:True),**kwargs)

    def test_invalid_optional_duration_abstains_without_changing_acceptance(self):
        fence=self.prepare();decision,done=self.evaluate(fence,[2_400_000]*3)
        self.assertEqual(decision.status,Status.ACCEPTED)
        self.assertTrue(self.commit(fence,decision,done,duration_ms=True))
        attempt=self.readings.attempts(METER)[0]
        self.assertIsNone(attempt.duration_ms)
        self.assertIsNone(attempt.model_score_ppm)
        self.assertEqual(self.readings.last_accepted(METER).raw_ml,2_400_000)


    def test_stage_timings_partial_exact_and_invalid_optional_data(self):
        fence=self.prepare();decision,done=self.evaluate(fence,[2_400_000]*3)
        self.assertTrue(self.commit(fence,decision,done,duration_ms=1000,
                                    stage_timings_ms={"camera":100,"preparation":200,"recognition":300}))
        first=self.readings.history_snapshot(METER)["attempts"][0]
        self.assertEqual(first["stage_timings_ms"],{"camera":100,"preparation":200,"recognition":300,"unmeasured":400})
        for invalid in ({"camera":True},{"camera":-1},{"camera":1001},{"camera":900,"recognition":200},
                        {"unknown":100},{"camera":"100"},{"camera":1.1}):
            fence=self.prepare();decision,done=self.evaluate(fence,[2_400_000]*3)
            self.assertTrue(self.commit(fence,decision,done,duration_ms=1000,stage_timings_ms=invalid))
            self.assertNotIn("stage_timings_ms",self.readings.history_snapshot(METER)["attempts"][0])
            self.assertEqual(self.readings.last_accepted(METER).raw_ml,2_400_000)
        fence=self.prepare();decision,done=self.evaluate(fence,[2_400_000]*3)
        self.assertTrue(self.commit(fence,decision,done,duration_ms=1000,stage_timings_ms={"camera":0}))
        self.assertEqual(self.readings.history_snapshot(METER)["attempts"][0]["stage_timings_ms"],{"camera":0,"unmeasured":1000})

    def test_real_sqlite_commit_is_inside_lease_guard(self):
        import threading
        from contextlib import contextmanager
        from unittest.mock import patch
        fence=self.prepare()
        decision,done=self.evaluate(fence,[2_400_000]*3)
        class Lease:
            def __init__(self):
                self.lock=threading.RLock()
                self.valid=True
            def __call__(self):
                with self.lock:
                    return self.valid
            def guard(self):
                return self.lock
        lease=Lease()
        entered=threading.Event()
        attempted=threading.Event()
        revoked=threading.Event()
        ordering=[]
        def revoke():
            if not entered.wait(3):
                return
            attempted.set()
            with lease.lock:
                lease.valid=False
                revoked.set()
        worker=threading.Thread(target=revoke,daemon=True)
        worker.start()
        connection=self.store.connect
        @contextmanager
        def traced():
            with connection() as db:
                def trace(statement):
                    if statement.strip().upper()=="COMMIT":
                        entered.set()
                        ordering.append(attempted.wait(2))
                        ordering.append(revoked.wait(.10))
                db.set_trace_callback(trace)
                yield db
        try:
            with patch.object(self.store,"connect",traced):
                self.assertTrue(self.commit(fence,decision,done,lease_check=lease))
        finally:
            entered.set()
            worker.join(3)
        self.assertEqual(ordering,[True,False])
        self.assertTrue(revoked.is_set())
        self.assertEqual(self.readings.last_accepted(METER).total_ml,2_400_000)

    def test_enabled_capacity_is_atomic_and_does_not_count_disabled(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from reader.configuration import ConfigurationConflict
        from uuid import uuid4
        enabled={**OPERATION,"max_rate_m3_per_hour":"360","enabled":True}
        disabled={**enabled,"enabled":False}
        def create(operation):
            return self.store.create_setup(str(uuid4()),"Synthetic",SOURCE,0,JPEG,BASE_ORIENTATION,
                                           DIGITS,DIALS,operation)
        # One fixture meter is already enabled. Fill to 255, leaving one
        # slot, then race two real independent configuration mutations.
        for _ in range(254):
            create(enabled)
        left,right=create(disabled),create(disabled)
        barrier=threading.Barrier(2)
        def enable(config):
            barrier.wait(timeout=3)
            try:
                result=self.store.patch_configuration(config["id"],config["revision"],"operation",
                    {"operation":enabled,"confirm_baseline":False},None)
            except ConfigurationConflict:
                return False
            return result["operation"]["enabled"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=tuple(pool.map(enable,(left,right)))
        self.assertEqual(sorted(outcomes),[False,True])
        self.assertFalse(create(disabled)["operation"]["enabled"])
        with self.assertRaises(ConfigurationConflict):
            create(enabled)
        # Verify the user-facing HTTP conflict without starting acquisition.
        from fastapi.testclient import TestClient
        from reader.app import create_app
        from test_calibration_api import setup_body
        blocked=left if not outcomes[0] else right
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url="http://localhost") as client:
            response=client.post("/api/v1/meters/setup",json=setup_body(JPEG.data,
                source_id=SOURCE,source_revision=0,operation=enabled))
            self.assertEqual(response.status_code,409,response.text)
            self.assertIn("256 enabled meters",response.json()["detail"])
            response=client.patch(f"/api/v1/meters/{blocked['id']}/configuration",json={
                "expected_revision":blocked["revision"],"step":"operation","confirm_baseline":False,
                "operation":enabled})
            self.assertEqual(response.status_code,409,response.text)
            self.assertIn("256 enabled meters",response.json()["detail"])
        # Editing an already-enabled meter does not consume another slot.
        current=self.store.get_configuration(METER)
        changed=self.store.patch_configuration(METER,current["revision"],"operation",
            {"operation":{**enabled,"interval_seconds":600},"confirm_baseline":False},None)
        self.assertTrue(changed["operation"]["enabled"])
        # Explicit disable frees the slot; the previously rejected meter can
        # then be enabled without clearing unrelated meters.
        self.store.patch_configuration(METER,changed["revision"],"operation",
            {"operation":disabled,"confirm_baseline":False},None)
        blocked=left if not outcomes[0] else right
        updated=self.store.patch_configuration(blocked["id"],blocked["revision"],"operation",
            {"operation":enabled,"confirm_baseline":False},None)
        self.assertTrue(updated["operation"]["enabled"])

    def test_initial_manual_baseline_not_accepted_restart_rejection_and_progression(self):
        from reader.reading_store import ReadingStore
        fence=self.prepare()
        self.assertEqual(fence.snapshot.confirmed.raw_ml,2_300_000)
        self.assertIsNone(self.readings.last_accepted(METER))
        decision,done=self.evaluate(fence,[2_400_000,2_400_000,2_500_000])
        self.assertEqual(decision.status,Status.ACCEPTED)
        self.assertTrue(self.commit(fence,decision,done))
        event=self.readings.last_accepted(METER)
        self.assertEqual((event.raw_ml,event.total_ml),(2_500_000,2_500_000))
        self.assertEqual(self.store.get_configuration(METER)["operation"]["baseline_m3"],"2.3")
        self.assertFalse(self.commit(fence,decision,done)) # duplicate cannot republish
        self.readings=ReadingStore(self.store)
        self.readings.initialize()
        nxt=self.prepare()
        self.assertGreater(nxt.first_sequence,fence.last_sequence)
        self.assertEqual(nxt.snapshot.confirmed.raw_ml,2_500_000)
        bad,done=self.evaluate(nxt,[2_500_000]*3,reject=True)
        self.assertEqual(bad.status,Status.REJECTED)
        self.assertTrue(self.commit(nxt,bad,done))
        self.assertEqual(self.readings.last_accepted(METER),event)
        retry=self.prepare()
        self.assertEqual(retry.snapshot.watermark,bad.watermark)
        good,done=self.evaluate(retry,[2_500_000,2_600_000,2_600_000])
        self.assertTrue(self.commit(retry,good,done))
        self.assertEqual(self.readings.last_accepted(METER).total_ml,2_600_000)

    def test_generation_source_aba_and_superseded_attempt_cas(self):
        first=self.prepare()
        decision,done=self.evaluate(first,[2_300_000]*3)
        second=self.prepare()
        self.assertFalse(self.commit(first,decision,done))
        self.assertGreater(second.first_sequence,first.last_sequence)
        new,done=self.evaluate(second,[2_300_000]*3)
        self.store.update_source(SOURCE,{"name":"Renamed"})
        self.assertFalse(self.commit(second,new,done))
        self.assertIsNone(self.readings.last_accepted(METER))
        third=self.prepare()
        d,done=self.evaluate(third,[2_300_000]*3)
        self.assertFalse(self.commit(third,d,done,lease_check=lambda:False))
        self.assertIsNone(self.readings.last_accepted(METER))

    def test_atomic_rollback_and_unique_attempt_consumption(self):
        fence=self.prepare()
        decision,done=self.evaluate(fence,[2_400_000]*3)
        with self.store.connect() as db:
            db.execute("""CREATE TRIGGER broken_history BEFORE INSERT ON accepted_history
                         BEGIN SELECT RAISE(ABORT,'synthetic failure'); END""")
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            self.commit(fence,decision,done)
        self.assertIsNone(self.readings.last_accepted(METER))
        self.assertEqual(self.readings.history(METER),[])
        with self.store.connect() as db:
            db.execute("DROP TRIGGER broken_history")
        self.assertTrue(self.commit(fence,decision,done))
        self.assertEqual(len(self.readings.history(METER)),1)
        self.assertFalse(self.commit(fence,decision,done))

    def test_explicit_replacement_resets_physical_baseline_preserves_old_accepted(self):
        from reader.reading_store import ReadingConflict
        first=self.prepare()
        d,done=self.evaluate(first,[2_400_000]*3)
        self.assertTrue(self.commit(first,d,done))
        accepted=self.readings.last_accepted(METER)
        conf=self.store.get_configuration(METER)
        updated=self.store.patch_configuration(METER,conf["revision"],"operation",
              {"operation":{**OPERATION,"max_rate_m3_per_hour":"360","baseline_m3":"0.1"},"confirm_baseline":True},None)
        with self.assertRaises(ReadingConflict):
            self.prepare()
        with self.store.connect() as db:
            manual=db.execute("SELECT id FROM manual_baseline_events WHERE meter_id=? ORDER BY id DESC LIMIT 1",(METER,)).fetchone()[0]
        self.readings.confirm_resume(METER,updated["revision"],JPEG.digest,manual,accepted.observation_id)
        self.store.patch_configuration(METER,updated["revision"],"operation",
              {"operation":{**OPERATION,"max_rate_m3_per_hour":"360","baseline_m3":"0.1","enabled":True},
               "confirm_baseline":False},None)
        self.assertEqual(self.readings.last_accepted(METER),accepted)
        nxt=self.prepare()
        self.assertEqual((nxt.snapshot.confirmed.raw_ml,nxt.snapshot.confirmed.total_ml),(100_000,100_000))
        d,done=self.evaluate(nxt,[200_000]*3)
        self.assertTrue(self.commit(nxt,d,done))
        self.assertEqual((self.readings.last_accepted(METER).raw_ml,self.readings.last_accepted(METER).total_ml),(200_000,200_000))
        self.assertEqual(self.readings.history(METER)[-1],accepted)
        self.assertEqual(len(self.readings.history(METER)),2)

    def test_rollover_requires_explicit_layout_capacity(self):
        conf=self.store.get_configuration(METER)
        self.store.patch_configuration(METER,conf["revision"],"operation",
          {"operation":{**OPERATION,"max_rate_m3_per_hour":"360","baseline_m3":"9.8"},"confirm_baseline":True},None)
        with self.store.connect() as db:
            db.execute("UPDATE manual_baseline_events SET recorded_at=? WHERE meter_id=?",
                       ("2025-01-01T00:00:00+00:00",METER))
        fence=self.prepare()
        bad,done=self.evaluate(fence,[9_900_000,0,100_000],wrap_sides=("before","after",None))
        self.assertEqual(bad.status,Status.REJECTED)
        self.assertTrue(self.commit(fence,bad,done))
        self.assertIsNone(self.readings.last_accepted(METER))
        conf=self.store.get_configuration(METER)
        self.store.patch_configuration(METER,conf["revision"],"operation",
          {"operation":{**OPERATION,"max_rate_m3_per_hour":"360","baseline_m3":"9.8","enabled":True,
                        "rollover_capacity_m3":"10"},"confirm_baseline":False},None)
        fence=self.prepare(capacity=10_000_000)
        good,done=self.evaluate(fence,[9_900_000,0,100_000],wrap_sides=("before","after",None))
        self.assertEqual(good.status,Status.ACCEPTED,good)
        self.assertTrue(self.commit(fence,good,done))
        event=self.readings.last_accepted(METER)
        self.assertEqual((event.raw_ml,event.total_ml),(100_000,10_100_000))

    def test_forged_decision_fields_are_never_committed(self):
        fence=self.prepare()
        d,done=self.evaluate(fence,[2_400_000]*3)
        from reader.consensus import Watermark
        for bad in (replace(d,accepted=replace(d.accepted,total_ml=9_000_000)),
                    replace(d,accepted=replace(d.accepted,capture_id="other")),
                    replace(d,watermark=Watermark(fence.last_sequence+1,d.watermark.observed_at_ms)),
                    replace(d,status=Status.REJECTED)):
            with self.assertRaises(ValueError):
                self.commit(fence,bad,done)
            self.assertEqual(self.readings.history(METER),[])
            self.assertEqual(self.readings.attempts(METER),[])
        # Cancellation occurring after database writes but before commit rolls
        # back history, state and watermark as one unit.
        checks=iter((True,False))
        self.assertFalse(self.commit(fence,d,done,lease_check=lambda:next(checks)))
        self.assertIsNone(self.readings.last_accepted(METER))
        self.assertEqual(self.readings.attempts(METER),[])
        self.assertTrue(self.commit(fence,d,done))

    def test_provisional_consumes_watermark_without_accepted_history(self):
        fence=self.prepare()
        prior=fence.snapshot.confirmed
        start=prior.observed_at_ms+24*3600*1000
        frames=tuple(Frame(METER,fence.snapshot.calibration_revision,fence.snapshot.acquisition_revision,
              fence.capture_id(fence.first_sequence+i),fence.first_sequence+i,start+i*1000,
              (RegionEvidence("digit-one",3_000_000,990_000,"resolved"),
               RegionEvidence("dial-tenth",300_000,990_000,"resolved")),990_000,True) for i in range(3))
        attempt=Attempt(frames,start,start+2500,True)
        d=evaluate_burst(fence.snapshot,fence.layout,attempt,POLICY)
        self.assertEqual(d.status,Status.CORROBORATION_REQUIRED)
        self.assertTrue(self.commit(fence,d,attempt.completed_at_ms))
        self.assertIsNone(self.readings.last_accepted(METER))
        self.assertEqual(self.readings.attempts(METER)[0].status,"provisional")
        nxt=self.prepare()
        self.assertEqual(nxt.snapshot.confirmed,prior)
        self.assertEqual(nxt.snapshot.watermark,d.watermark)
        self.assertGreater(nxt.first_sequence,fence.last_sequence)

    def test_failed_attempt_does_not_consume_unobserved_capture_reservation(self):
        fence=self.prepare()
        done=fence.snapshot.confirmed.observed_at_ms+10000
        self.assertTrue(self.commit(fence,None,done,failed_reason="camera_timeout"))
        latest=self.readings.attempts(METER)[0]
        self.assertEqual((latest.status,latest.reason,latest.consecutive_failures),("failed","camera_timeout",1))
        nxt=self.prepare()
        self.assertEqual(nxt.snapshot.watermark,fence.snapshot.watermark)
        self.assertGreater(nxt.first_sequence,fence.last_sequence)
        self.assertIsNone(self.readings.last_accepted(METER))

    def test_missing_durable_cumulative_state_cannot_reinitialize_over_accepted_event(self):
        from reader.reading_store import ReadingConflict
        fence=self.prepare()
        d,done=self.evaluate(fence,[2_400_000]*3)
        self.assertTrue(self.commit(fence,d,done))
        prior=self.readings.last_accepted(METER)
        with self.store.connect() as db:
            db.execute("DELETE FROM reading_state WHERE meter_id=?",(METER,))
        self.assertTrue(self.readings.overview(METER)["resume_required"])
        with self.assertRaises(ReadingConflict):
            self.prepare()
        self.assertEqual(self.readings.last_accepted(METER),prior)

    def test_retention_diagnostics_never_evict_last_accepted(self):
        from reader.reading_store import DiagnosticPair
        for i in range(5):
            fence=self.prepare()
            d,done=self.evaluate(fence,[2_300_000]*3)
            self.assertTrue(self.commit(fence,d,done,diagnostic=DiagnosticPair(JPEG,JPEG)))
        self.assertEqual(len(self.readings.history(METER)),2)
        attempts=self.readings.attempts(METER)
        self.assertEqual(len(attempts),3)
        self.assertEqual(sum(a.has_diagnostic for a in attempts),1)
        event=self.readings.last_accepted(METER)
        self.assertEqual(event.observation_id,attempts[0].observation_id)
        self.assertIsNotNone(self.readings.diagnostic(METER,event.observation_id))
        self.assertIsNone(self.readings.diagnostic(METER,attempts[-1].observation_id))

    def test_operator_retention_applies_on_startup_without_erasing_last_accepted(self):
        import os
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from reader.app import create_app
        from reader.reading_store import DiagnosticPair,Retention
        self.assertEqual(Retention.from_environment({}),Retention())
        for field,value in (("WMR_HISTORY_COUNT","0"),("WMR_ATTEMPT_COUNT","1001"),
                            ("WMR_DIAGNOSTIC_COUNT","-1"),("WMR_DIAGNOSTIC_TOTAL_BYTES","999999999"),
                            ("WMR_HISTORY_COUNT","NaN")):
            with self.subTest(field=field,value=value),self.assertRaises(ValueError):
                Retention.from_environment({field:value})
        for i in range(3):
            fence=self.prepare()
            decision,done=self.evaluate(fence,[2_300_000]*3)
            self.assertTrue(self.commit(fence,decision,done,diagnostic=DiagnosticPair(JPEG,JPEG)))
        last=self.readings.last_accepted(METER)
        settings={"WMR_HISTORY_COUNT":"1","WMR_ATTEMPT_COUNT":"1",
                  "WMR_DIAGNOSTIC_COUNT":"0","WMR_DIAGNOSTIC_TOTAL_BYTES":"0"}
        with patch.dict(os.environ,settings),TestClient(create_app(self.store.path,start_scheduler=False),base_url="http://localhost") as client:
            response=client.get(f"/api/v1/meters/{METER}/history")
            self.assertEqual(response.status_code,200)
            result=response.json()
            self.assertEqual([x["observation_id"] for x in result["readings"]],[last.observation_id])
            self.assertEqual(len(result["attempts"]),1)
            self.assertFalse(result["attempts"][0]["has_diagnostic"])
        with self.store.connect() as db:
            for table,count in (("accepted_history",1),("reading_attempts",1),("reading_diagnostics",0)):
                self.assertEqual(db.execute("SELECT COUNT(*) FROM "+table).fetchone()[0],count)
        self.assertEqual(self.readings.last_accepted(METER),last)


if __name__=="__main__":
    unittest.main()
