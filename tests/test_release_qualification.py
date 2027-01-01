"""Qualification helper contracts without starting or contacting Docker."""
import importlib.util
import os
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
import io

spec = importlib.util.spec_from_file_location("release_qualify",Path(__file__).parent/"release"/"qualify.py")
q = importlib.util.module_from_spec(spec)
spec.loader.exec_module(q)


class ReleaseQualificationTests(unittest.TestCase):
    def test_exact_cgroup_units_and_missing_counter_fail_closed(self):
        data = """[memory.current]
104857600
[memory.peak]
209715200
[memory.max]
262144000
[cpu.stat]
usage_usec 1000000
[memory.events]
oom 0
oom_kill 0
[proc]
VmRSS: 51200 kB
"""
        first=q.parse_counters(data)
        last=q.parse_counters(data.replace("usage_usec 1000000","usage_usec 2000000")
                              .replace("104857600","157286400"))
        self.assertEqual(q.summarize_samples([first,last],2.,[.2,.3]),{
            "sample_count":2,"elapsed_seconds":2.,"cgroup_peak_mib":200.,
            "cgroup_sample_median_mib":125.,"pid1_rss_sample_max_mib":50.,
            "memory_limit_mib":250.,"oom_kill_delta":0,"cpu_mean_one_core_pct":50.,
            "request_count":2,"requests_per_wall_second":1.,"latency_ms_median":250.,
            "latency_ms_max":300.})
        with self.assertRaises(RuntimeError):q.parse_counters(data.replace("memory.peak","missing"))
        self.assertIsNone(q.parse_counters(data.replace("262144000","max"))["memory.max"])

    def test_requested_memory_limit_must_be_actual_cgroup_cap(self):
        q.verify_memory_limit({"memory.max":512*1024**2},512)
        q.verify_memory_limit({"memory.max":None},None)
        for counters in ({},{"memory.max":None},{"memory.max":1024**3}):
            with self.assertRaises(RuntimeError):
                q.verify_memory_limit(counters,512)

    def test_runtime_versions_reads_only_bounded_aggregate_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            deployment=q.Deployment(Path(temporary),31337,512)
            deployment.reader_id="synthetic-reader"
            aggregate={"python":"3.12.16","architecture":"x86_64","logical_cpus":2,
                       "packages":{"pillow":"13.0.0"},"stock_ocr":"tesseract 5.5.0"}
            with patch.object(deployment,"command",return_value=json.dumps(aggregate).encode()) as command:
                self.assertEqual(deployment.runtime_versions(),aggregate)
            arguments=command.call_args.args[0]
            self.assertEqual(arguments[:5],["docker","--context","default","exec","synthetic-reader"])
            self.assertIn("importlib.metadata",arguments[-1])
            self.assertNotIn("os.environ",arguments[-1])

    def test_runtime_restart_invalidates_resource_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            deployment=q.Deployment(Path(temporary),31337,512)
            deployment.reader_id="synthetic-reader"
            deployment.start_identity=("first-start",0)
            reader={"Config":{"Labels":{"com.docker.compose.project":deployment.project}},
                    "State":{"Running":True,"OOMKilled":False,"StartedAt":"first-start"},"RestartCount":0}
            with patch.object(deployment,"command",return_value=json.dumps([reader]).encode()):
                deployment.verify_steady()
            reader["RestartCount"]=1
            with patch.object(deployment,"command",return_value=json.dumps([reader]).encode()):
                with self.assertRaises(RuntimeError):deployment.verify_steady()

    def test_inherited_remote_and_live_settings_discarded(self):
        with patch.dict(os.environ,{"DOCKER_HOST":"tcp://remote.invalid:2376",
            "DOCKER_CONTEXT":"remote","COMPOSE_FILE":"/other/compose.yml",
            "COMPOSE_PROJECT_NAME":"production","WMR_BIND_ADDRESS":"0.0.0.0",
            "WMR_MQTT_PASSWORD":"private-placeholder","HTTPS_PROXY":"http://proxy.invalid"},clear=True):
            env=q.docker_env(31337)
        self.assertEqual(env,{"WMR_BIND_ADDRESS":"127.0.0.1","WMR_PORT":"31337","WMR_ALLOWED_HOSTS":""})

    def test_remote_context_refused_without_any_cleanup_or_mutation(self):
        with tempfile.TemporaryDirectory() as temporary:
            deployment=q.Deployment(Path(temporary),31337,None)
            with patch.object(deployment,"command",return_value=b"tcp://remote.invalid:2376") as command:
                with self.assertRaises(RuntimeError):deployment.start()
                deployment.close()
            self.assertEqual(command.call_count,1)
            self.assertIn("inspect",command.call_args.args[0])

    def test_context_exports_only_exact_committed_build_inputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            target=Path(temporary)
            recorded=[]
            def fake_run(args,**kw):
                recorded.append(args[-1])
                return {"HEAD":b"abcdef\n","abcdef:.dockerignore":b"**\n!Dockerfile\n!reader/app.py\n",
                        "abcdef:compose.yaml":b"services: {}\n","abcdef:Dockerfile":b"FROM scratch\n",
                        "abcdef:reader/app.py":b"# public\n"}[args[-1]]
            with patch.object(q,"run",side_effect=fake_run):
                self.assertEqual(q.committed_context(target),"abcdef")
            self.assertEqual(set(p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()),
                             {".dockerignore","empty.env","compose.yaml","Dockerfile","reader/app.py"})
            self.assertNotIn("captures",str(recorded))
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(q,"run",side_effect=[b"abcdef\n",b"**\n!../private.jpg\n"]):
                with self.assertRaises(RuntimeError):q.committed_context(Path(temporary))

    def test_only_local_http_paths(self):
        h=q.LocalHttp(31337)
        for path in ("http://remote.invalid","//remote.invalid"):
            with self.assertRaises(ValueError):h.request(path)

    def test_synthetic_fixture_geometry_and_blank_are_generated(self):
        # Linux CI font is installed for the bundled stock OCR smoke. This
        # fixture test should not make a local Windows developer install it.
        if not Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf").is_file():
            self.skipTest("DejaVu test font unavailable")
        jpeg,regions=q.synthetic_panel();blank,blank_regions=q.synthetic_panel(blank=True)
        self.assertEqual(Image.open(io.BytesIO(jpeg)).size,(1600,1200))
        self.assertNotEqual(jpeg,blank)
        self.assertEqual(regions,blank_regions)
        self.assertEqual([r["exponent"] for r in regions],list(range(4,-4,-1)))
        body=q.setup_body(jpeg,regions)
        self.assertIsNone(body["source_id"])
        self.assertFalse(body["operation"]["ha_included"])

    def test_no_model_default_and_explicit_stock_are_distinct(self):
        config={"id":"synthetic-only","revision":1,"reference":{"digest":"a"*64}}
        phase={key:None for key in ("candidate","raw_phase_tenth","phase_tenth","adjacent",
            "group_mass","missing_mass","masses","experimental_candidate","experimental_adjacent",
            "experimental_phase_tenth")}
        unavailable={"status":"unreadable","reason":"phase_engine_unavailable","candidate":None,
                     "confidence":None,"raw_candidate":None,"phase":phase}
        stock={"status":"candidate","reason":"settled_candidate","candidate":7,
               "confidence":.95,"raw_candidate":7,"phase":None}
        class FixtureHttp:
            def __init__(self):self.body=None;self.corrupt=False
            def request(self,path,body=None,*,raw=False):
                if body is None:return config
                self.body=body
                engine=body.get("engine","phase")
                row=unavailable if engine=="phase" else stock
                if self.corrupt:row={**row,"candidate":7}
                return (json.dumps({"engine":engine,"revision":1,"regions":[row]*8}).encode(),
                        {"Cache-Control":"no-store"})
        http=FixtureHttp()
        counts=q.diagnostics(http,config,"phase",expect_no_model=True)
        self.assertNotIn("engine",http.body)
        self.assertEqual(counts["engine_unavailable"],8)
        self.assertEqual(counts["candidate"],0)
        counts=q.diagnostics(http,config,"stock")
        self.assertEqual(http.body["engine"],"stock")
        self.assertEqual(counts["candidate"],8)
        with self.assertRaises(ValueError):q.diagnostics(http,config,"phase")
        http.corrupt=True
        with self.assertRaises(RuntimeError):q.diagnostics(http,config,"phase",expect_no_model=True)


class ScheduledReleaseResourceTests(unittest.TestCase):
    def setUp(self):
        import sys
        scheduled_spec = importlib.util.spec_from_file_location(
            "release_qualify_scheduled",Path(__file__).parent/"release"/"qualify_scheduled.py")
        self.s = importlib.util.module_from_spec(scheduled_spec)
        with patch.dict(sys.modules,{"qualify":q}):
            scheduled_spec.loader.exec_module(self.s)

    def test_no_model_gate_and_attempt_identity(self):
        event={"observation_id":"synthetic-1","status":"rejected","reason":"clock_unverified",
               "has_diagnostic":True,"duration_ms":22,"consecutive_failures":1}
        state={"last_accepted":None,"latest_attempt":event}
        self.assertEqual(self.s.verified_attempt(state,None,1),event)
        self.assertIsNone(self.s.verified_attempt(state,"synthetic-1",2))
        for changes in ({"status":"accepted"},{"has_diagnostic":False},{"duration_ms":None},
                        {"duration_ms":True},{"consecutive_failures":2}):
            with self.subTest(changes=changes),self.assertRaises(RuntimeError):
                self.s.verified_attempt({**state,"latest_attempt":{**event,**changes}},None,1)
        with self.assertRaises(RuntimeError):
            self.s.verified_attempt({**state,"last_accepted":{}},None,1)

    def test_setup_uses_real_source_but_ha_off_and_paused(self):
        class Http:
            def request(self,path,body=None,**kwargs):
                if path.endswith("home-assistant"):
                    return {"enabled":False}
                if path.endswith("recognition-engine"):
                    return {"phase":{"available":False}}
                if path.endswith("sources"):
                    self.source=body
                    return {"id":"source","revision":0}
                if path.endswith("capture"):
                    return b"synthetic-image",{}
                if path.endswith("setup"):
                    self.setup=body
                    return {"id":"meter"}
                raise AssertionError(path)
        http=Http()
        config,digest=self.s.setup_reader(http,"http://10.2.3.4:8090/snapshot.jpg",60,2)
        self.assertEqual(config,{"id":"meter"})
        self.assertEqual(len(digest),64)
        self.assertEqual(http.source["url"],"http://10.2.3.4:8090/snapshot.jpg")
        operation=http.setup["operation"]
        self.assertEqual((operation["interval_seconds"],operation["frames_per_attempt"],operation["retry_count"]),(60,2,0))
        self.assertIs(operation["enabled"],False)
        self.assertIs(operation["ha_included"],False)

    def test_scheduled_workload_separates_actual_durations_from_poll_timing(self):
        fixture_events=[{"observation_id":f"synthetic-{i}","status":"rejected",
                         "reason":"clock_unverified","has_diagnostic":True,
                         "duration_ms":100*i,"consecutive_failures":i}
                        for i in (1,2)]
        class Http:
            def __init__(self):self.current=0;self.paused=True;self.patches=[]
            def patch(self,path,body):
                self.patches.append((path,body));self.paused=not body["enabled"]
                return {"id":"meter","revision":len(self.patches),"operation":{"enabled":not self.paused}}
            def request(self,path,body=None,raw=False):
                if raw:
                    return path.encode(),{}
                if not self.paused:self.current+=1
                return {"last_accepted":None,"latest_attempt":fixture_events[self.current-1],
                        "schedule":{"state":"paused" if self.paused else "scheduled"}}
        class Deployment:
            def __init__(self):self.calls=0;self.verified=False
            def resources(self):
                self.calls+=1
                return {"memory.current":100*1024**2,"memory.peak":200*1024**2,
                        "memory.max":512*1024**2,"memory.oom_kill":0,
                        "cpu.usage_usec":self.calls*1000,"pid1.rss_bytes":50*1024**2}
            def verify_steady(self):self.verified=True
        http=Http();deployment=Deployment()
        # The mocked workload can finish inside one Windows timer tick.
        # Supply deterministic advancing monotonic time only in this test.
        from itertools import count
        ticks=count()
        with patch.object(self.s.time,"sleep"),patch.object(self.s.time,"monotonic",side_effect=lambda: next(ticks)/1000):
            saved,events,metrics=self.s.scheduled_workload(deployment,http,{"id":"meter","revision":0},
                                                           "a"*64,2,30,512)
        self.assertTrue(deployment.verified)
        self.assertEqual(events,fixture_events)
        self.assertEqual(metrics["attempt_count"],2)
        self.assertEqual(metrics["attempt_latency_ms_median"],150.)
        self.assertEqual(metrics["attempt_latency_ms_max"],200.)
        self.assertNotIn("request_count",metrics)
        self.assertEqual(http.patches,[("/api/v1/meters/meter/acquisition",{"expected_revision":0,"enabled":True}),
                                       ("/api/v1/meters/meter/acquisition",{"expected_revision":1,"enabled":False})])
        self.assertFalse(saved["operation"]["enabled"])
