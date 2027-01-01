"""Bounded accepted-series HTTP contract: synthetic local SQLite only."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from reader.app import create_app
from reader.consensus import Status
from reader.reading_store import DiagnosticPair, ReadingStore, Retention
from reader.security import HA_SUPERVISOR_IP
from reader.store import Store
from test_haos_ingress import HEADERS
from test_reading_store import METER, JPEG
import test_reading_store


class ReadingSeriesTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.store=Store(Path(temp.name)/"series.sqlite3");self.store.initialize()
        self.meter=self.store.meters()[0]["id"]
        self.path=f"/api/v1/meters/{self.meter}/reading-series"

    def insert_events(self,meter,rows):
        # Exercise retention/order on deliberately non-chronological inserts;
        # direct synthetic rows test the read seam, not recognition acceptance.
        with self.store.connect() as db:
            db.executemany(
                """INSERT INTO accepted_history(observation_id,meter_id,raw_ml,total_ml,observed_at_ms,
                       calibration_revision,acquisition_revision,capture_sequence)
                    VALUES(?,?,?,?,?,?,?,?)""",
                ((str(uuid4()),meter,total,0,stamp,"calibration","acquisition",seq)
                 for seq,stamp,total in rows))

    def test_order_exact_values_and_scope(self):
        self.insert_events(self.meter,[(1,4000,4000000),(3,2000,2000001),(2,2000,2000002),(4,3000,3000000)])
        series=ReadingStore(self.store).reading_series(self.meter)
        self.assertEqual(series,{"meter_id":self.meter,"points":[
            {"observed_at_ms":2000,"raw_m3":"2.000001","break_before":False},
            {"observed_at_ms":2000,"raw_m3":"2.000002","break_before":False},
            {"observed_at_ms":3000,"raw_m3":"3","break_before":False},
            {"observed_at_ms":4000,"raw_m3":"4","break_before":False}]})
        limited=ReadingStore(self.store,Retention(history_count=2)).reading_series(self.meter)
        self.assertEqual(limited["points"],series["points"][::2])
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url="http://localhost") as client:
            response=client.get(self.path)
            self.assertEqual(response.status_code,200);self.assertEqual(response.json(),series)
            self.assertEqual(response.headers["cache-control"],"no-store")
            self.assertEqual(response.headers["cross-origin-resource-policy"],"same-origin")
            other=client.post("/api/v1/meters",json={"name":"Synthetic separate","baseline_m3":"1"}).json()["id"]
            self.insert_events(other,[(1,6000,9000000)])
            self.assertEqual(client.get(self.path).json(),series)
            self.assertEqual(client.get(self.path.replace(self.meter,other)).json(),
                             {"meter_id":other,"points":[{"observed_at_ms":6000,"raw_m3":"9","break_before":False}]})
            self.assertEqual(client.get(self.path.replace(self.meter,str(uuid4()))).status_code,404)
            self.assertEqual(client.get(self.path.replace(self.meter,"invalid")).status_code,404)
            self.assertEqual(client.get(self.path+"?limit=99999").status_code,422)

    def test_cap_uses_existing_retention_and_does_not_prune(self):
        self.insert_events(self.meter,[(i,i,i) for i in range(1,10002)])
        readings=ReadingStore(self.store,Retention(history_count=10000))
        result=readings.reading_series(self.meter)
        self.assertEqual(len(result["points"]),10000)
        self.assertEqual(result["points"][0],{"observed_at_ms":2,"raw_m3":"0.000002","break_before":False})
        self.assertEqual(result["points"][-1],{"observed_at_ms":10001,"raw_m3":"0.010001","break_before":False})
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM accepted_history").fetchone()[0],10001)

    def test_only_durable_accepted_consensus_not_manual_or_diagnostics(self):
        fixture=test_reading_store.ReadingStoreTests("test_initial_manual_baseline_not_accepted_restart_rejection_and_progression")
        fixture.setUp();self.addCleanup(fixture.doCleanups)
        readings=fixture.readings
        self.assertEqual(readings.reading_series(METER),{"meter_id":METER,"points":[]})
        for raw in (2400000,2500000,2600000):
            fence=fixture.prepare();decision,done=fixture.evaluate(fence,[raw]*3)
            self.assertEqual(decision.status,Status.ACCEPTED);self.assertTrue(fixture.commit(fence,decision,done))
        fence=fixture.prepare();decision,done=fixture.evaluate(fence,[2700000]*3,reject=True)
        self.assertNotEqual(decision.status,Status.ACCEPTED)
        self.assertTrue(fixture.commit(fence,decision,done,diagnostic=DiagnosticPair(JPEG,JPEG)))
        result=readings.reading_series(METER)
        self.assertEqual([p["raw_m3"] for p in result["points"]],["2.5","2.6"])
        self.assertEqual(len(readings.history(METER)),2)
        self.assertGreater(result["points"][1]["observed_at_ms"],result["points"][0]["observed_at_ms"])

    def test_exact_max_volume_and_invalid_timestamp_fail_closed(self):
        self.insert_events(self.meter,[(1,4000,9223372036854775807)])
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url="http://localhost") as client:
            response=client.get(self.path)
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()["points"],[
                {"observed_at_ms":4000,"raw_m3":"9223372036854.775807","break_before":False}])
            # A row outside the browser's exact date domain is not silently
            # skipped, rounded or fabricated as an apparently valid point.
            self.insert_events(self.meter,[(2,253402300799999,9223372036854775807)])
            self.assertEqual(client.get(self.path).json()['points'][-1],
                             {'observed_at_ms':253402300799999,"raw_m3":'9223372036854.775807',"break_before":False})
            self.insert_events(self.meter,[(3,253402300800000,1)])
            response=client.get(self.path)
            self.assertEqual(response.status_code,409)
            self.assertEqual(response.headers["cache-control"],"no-store")
            self.assertNotIn("points",response.json())

    def test_physical_reading_only_and_discontinuous_manual_reset(self):
        self.insert_events(self.meter,[(1,1000,12_300_000),(2,2000,12_400_000),(3,4000,100_000),(4,5000,200_000)])
        with self.store.connect() as db:
            # Old cumulative totals intentionally differ from physical values.
            db.execute("UPDATE accepted_history SET total_ml=raw_ml+1000000000")
            prev=db.execute("SELECT observation_id FROM accepted_history WHERE capture_sequence=2").fetchone()[0]
            db.execute("INSERT INTO reading_resumes(meter_id,manual_event_id,source_revision,calibration_revision,previous_observation_id,raw_ml,retained_total_ml,observed_at_ms) VALUES(?,?,?,?,?,?,?,?)",
                       (self.meter,1,1,"calibration",prev,0,1012400000,3000))
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url="http://localhost") as c:
            points=c.get(self.path).json()["points"]
            self.assertEqual([x["raw_m3"] for x in points],["12.3","12.4","0.1","0.2"])
            self.assertEqual([x["break_before"] for x in points],[False,False,True,False])
            self.assertTrue(all("total_m3" not in x for x in points))
            history=c.get(self.path.replace("reading-series","history")).json()["readings"]
            self.assertEqual([x["raw_m3"] for x in history],["0.2","0.1","12.4","12.3"])
            self.assertTrue(all("total_m3" not in x for x in history))

    def test_ingress_and_cross_site_guards(self):
        with patch.dict("os.environ",{"WMR_DEPLOYMENT":"haos"},clear=False):
            app=create_app(self.store.path,start_scheduler=False)
        with TestClient(app,base_url="http://localhost",client=(HA_SUPERVISOR_IP,12345)) as c:
            response=c.get(self.path,headers=HEADERS)
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json(),{"meter_id":self.meter,"points":[]})
            self.assertEqual(response.headers["cache-control"],"no-store")
            self.assertEqual(c.get(self.path,headers={**HEADERS,"sec-fetch-site":"cross-site"}).status_code,403)
        with TestClient(app,base_url="http://localhost",client=("192.168.10.5",12345)) as c:
            self.assertEqual(c.get(self.path,headers=HEADERS).status_code,403)
