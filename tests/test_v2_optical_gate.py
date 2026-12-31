"""Synthetic V2 optical policy gates; no private weights or physical captures."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from reader.consensus import Layout,Region
from reader.operational_identity import V2_OPERATIONAL_POLICY,V2_OPERATIONAL_SPEC
from reader.window_model import WindowDiagnosticModel,WindowDiagnosticObservation,configured_window_model
from reader.window_operational import operational_model_supported,operational_regions
from reader.wheel_phase import WheelPhaseEvidence,PhaseEngineUnavailable
from reader.model_package import MANIFEST_ENV
from test_window_model import SyntheticSession,model,write_package,digest
from test_alignment import frame
from reader.images import verify_jpeg
from test_vision import jpeg
from reader.store import Store
from reader.reading_store import ReadingStore

METER="12345678-1000-4000-8000-000000000001"
SOURCE="12345678-1000-4000-8000-000000000002"
DIGITS=[{"id":f"digit-{i}","rect":{"x":120000+i*95000,"y":250000,"width":85000,"height":180000},"exponent":4-i} for i in range(8)]
OP={"interval_seconds":300,"frames_per_attempt":3,"retry_count":0,"ha_included":False,"baseline_m3":"0","max_rate_m3_per_hour":"5","enabled":True}


def observations():
    return tuple(WindowDiagnosticObservation(r['id'],r['exponent'],WheelPhaseEvidence('uncertain','window_phase_uncertain',group_mass=.3),
                            i%10,.95,center_presence=.9,center_index=i*10+6,center_count=8) for i,r in enumerate(DIGITS))


class OpticalGateTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        store=Store(Path(tmp.name)/'synthetic.sqlite3');store.initialize()
        store.create_source(SOURCE,'Synthetic','http://192.168.10.2/image',None,None)
        ref=verify_jpeg(jpeg(frame()));self.reference=ref
        cfg=store.create_setup(METER,'Synthetic',SOURCE,0,ref,{'quarter_turns':0,'fine_millidegrees':0},DIGITS,[],OP)
        fence=ReadingStore(store).prepare(METER,cfg['revision'],3)
        self.configuration,self.layout=cfg,fence.layout

    def test_exact_raw_regions_and_diffuse_phase_evidence_without_calibrated_score(self):
        resolved=operational_regions(observations(),self.configuration,self.layout)
        self.assertIsNotNone(resolved)
        self.assertEqual(len(resolved),8)
        self.assertEqual([x.contribution_ml for x in resolved],[i*10**(10-i) for i in range(8)])
        self.assertTrue(all(x.status=='resolved' and x.confidence_ppm is None and x.raw_score_ppm==950000 for x in resolved))
        # The phase head is unqualified for this model; even its confident
        # suggestions are not evidence of mechanical transition/disagreement.
        variants=(WheelPhaseEvidence('uncertain','near_transition_boundary',group_mass=.81),
                  WheelPhaseEvidence('uncertain','low_phase_mass',group_mass=.85,experimental_adjacent=(0,1)),
                  WheelPhaseEvidence('uncertain','window_digit_phase_disagree',group_mass=.97),
                  WheelPhaseEvidence('transition_candidate','observed_adjacent_transition',adjacent=(9,0),group_mass=.97),
                  WheelPhaseEvidence('settled_candidate','observed_settled',candidate=7,group_mass=.97))
        for phase in variants:
            evidence=observations();self.assertIsNotNone(operational_regions((replace(evidence[0],evidence=phase),*evidence[1:]),self.configuration,self.layout))

    def test_no_guess_low_unknown_tied_center_missing_duplicate_foreign_raw_evidence(self):
        evidence=observations();first=evidence[0]
        variants=(replace(first,raw_confidence=.899999),replace(first,raw_candidate=None),replace(first,raw_confidence=float('nan')),
                  replace(first,raw_candidate=True),replace(first,center_presence=.749999),replace(first,center_presence=None),
                  replace(first,center_index=evidence[1].center_index),replace(first,center_count=9),
                  replace(first,region_id='foreign'),replace(first,region_id=evidence[1].region_id),replace(first,exponent=-6),
                  replace(first,raw_candidate=None,center_index=None,center_presence=None,evidence=WheelPhaseEvidence('unreadable','window_center_unmatched')))
        for invalid in variants:
            with self.subTest(invalid=invalid):self.assertIsNone(operational_regions((invalid,*evidence[1:]),self.configuration,self.layout))
        self.assertIsNone(operational_regions(evidence[:-1],self.configuration,self.layout))
        self.assertIsNone(operational_regions(list(evidence),self.configuration,self.layout))
        self.assertIsNone(operational_regions(evidence,{**self.configuration,'dials':[{'id':'dial'}]},self.layout))
        self.assertIsNone(operational_regions(evidence, self.configuration,replace(self.layout,regions=self.layout.regions[1:])))

    def test_last_center_exception_requires_exact_seven_leading_visible_matches(self):
        from reader.window_operational import last_center_observations
        full=tuple(replace(d,raw_top_score=d.raw_confidence,raw_reason="visible_digit") for d in observations())
        # Last center presence equal to the existing normal 0.75 threshold.
        full=(*full[:-1],replace(full[-1],center_presence=.75))
        self.assertIsNotNone(last_center_observations(full,self.configuration,self.layout))
        self.assertIsNone(last_center_observations((*full[:-1],replace(full[-1],raw_confidence=.949999,raw_top_score=.949999)),self.configuration,self.layout))
        last=replace(full[-1],raw_candidate=None,raw_confidence=None,raw_top_score=None,raw_reason=None,
            center_index=None,center_presence=None,center_count=7,evidence=WheelPhaseEvidence("unreadable","window_center_unmatched"))
        partial=tuple(replace(d,center_count=7) for d in full[:-1])+(last,)
        proof=last_center_observations(partial,self.configuration,self.layout)
        self.assertTrue(proof.absent_last_center);self.assertEqual(len(proof.digits),7)
        self.assertIsNone(operational_regions(partial,self.configuration,self.layout))
        for bad in (replace(last,center_count=8),replace(last,center_index=95),
                    replace(last,raw_reason="tied_class"),replace(last,raw_top_score=.6),
                    replace(last,evidence=WheelPhaseEvidence("unreadable","window_center_ambiguous"))):
            self.assertIsNone(last_center_observations((*partial[:-1],bad),self.configuration,self.layout))
        first=replace(partial[0],raw_candidate=None,raw_confidence=None,raw_top_score=None,raw_reason=None,center_index=None,
                      center_presence=None,evidence=WheelPhaseEvidence("unreadable","window_center_unmatched"))
        self.assertIsNone(last_center_observations((first,*partial[1:-1],replace(full[-1],center_count=7)),self.configuration,self.layout))

    def test_integrity_alone_synthetic_or_injected_spec_never_qualifies(self):
        synthetic=model(SyntheticSession());self.assertIsNone(synthetic.verified_spec);self.assertFalse(operational_model_supported(synthetic))
        injected=WindowDiagnosticModel(V2_OPERATIONAL_SPEC,b'synthetic-not-real-model',session_factory=lambda _:SyntheticSession())
        self.assertIsNone(injected.verified_spec);self.assertFalse(operational_model_supported(injected))
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp);manifest,artifact=write_package(folder)
            class FakeWorker:
                available=True
                def __init__(self,raw):self.raw=raw
                def close(self):self.available=False
            with patch.dict('os.environ',{MANIFEST_ENV:digest(manifest)},clear=True),patch('reader.window_model.PACKAGE_DIR',folder),patch('reader.window_model.WindowWorker',FakeWorker):
                verified=configured_window_model();self.assertIsNotNone(verified)
                self.assertEqual(verified.verified_spec.manifest_sha256,digest(manifest));self.assertFalse(operational_model_supported(verified))
                verified.close();self.assertIsNone(verified.verified_spec)
