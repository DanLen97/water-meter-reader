"""Protect the explicit public build-context boundary (Docker verifies it in CI)."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PUBLIC_BUILD_FILES = {
    "Dockerfile",
    "water_meter_reader/start.py",
    "requirements.txt",
    "reader/__init__.py",
    "reader/app.py",
    "reader/portable_config.py",
    "reader/alignment.py",
    "reader/proposals.py",
    "reader/vision.py",
    "reader/camera.py",
    "reader/calibration.py",
    "reader/configuration.py",
    "reader/images.py",
    "reader/security.py",
    "reader/store.py",
    "reader/consensus.py",
    "reader/reading_store.py",
    "reader/learning_store.py",
    "reader/training_schedule.py",
    "reader/learning_burst.py",
    "reader/learning_export.py",
    "web/learning.mjs",
    "reader/digit_evidence.py",
    "reader/physics_context.py",
    "reader/last_center.py",
    "reader/roller_corroboration.py",
    "reader/manual_bootstrap.py",
    "reader/mqtt_output.py",
    "reader/mqtt_transport.py",
    "reader/mqtt_settings.py",
    "reader/mqtt_runtime.py",
    "reader/scheduler.py",
    "reader/scheduler_runtime.py",
    "reader/attempt_timing.py",
    "reader/volume.py",
    "web/index.html",
    "web/reading-history.mjs",
    "web/attempt-evidence.mjs",
    "web/reading-chart.mjs",
    "web/ui-icons.mjs",
    "web/app.js",
    "web/calibration-geometry.mjs",
    "web/styles.css",
    "reader/roller.py",
    "reader/tesseract_roller.py",
    "reader/digit_calibration.py",
    "reader/recognition_diagnostic.py",
    "reader/region_crop.py",
    "reader/dials.py",
    "reader/dial_calibration.py",
    "web/recognition-diagnostic.mjs",
    "reader/wheel_phase.py",
    "reader/phase_carry.py",
    "reader/phase_runtime.py",
    "reader/model_package.py",
    "reader/phase_model.py",
    "reader/phase_model_worker.py",
    "reader/window_model.py",
    "reader/window_worker.py",
    "reader/v3_shadow.py",
    "reader/v3_shadow_r3.py",
    "reader/r3_primary.py",
    "reader/r3_pipeline.py",
    "reader/fallback_pilot.py",
    "reader/operational_identity.py",
    "reader/window_operational.py",
    "reader/host_clock.py",
    "reader/wheel_phase_calibration.py",
}


class BuildContextPolicyTests(unittest.TestCase):
    def test_only_exact_public_files_may_reenter_build_context(self):
        rules = [line.strip() for line in (ROOT / ".dockerignore").read_text().splitlines()
                 if line.strip() and not line.startswith("#")]
        self.assertEqual(rules[0], "**")
        self.assertEqual(len(rules), len(PUBLIC_BUILD_FILES) + 1)
        self.assertEqual(set(rules[1:]), {"!" + path for path in PUBLIC_BUILD_FILES})
