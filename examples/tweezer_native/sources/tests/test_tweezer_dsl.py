"""TaiyiDSL 主机测试；不导入 ARTIQ，不访问硬件。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import Mock, patch

from tweezer_dsl.frames import image_pairs
from tweezer_dsl.native import Settings
from tweezer_dsl.offline import offline_lab
from tweezer_dsl.rf import build_rf, gate_times, run_rf


class OfflineChecks(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lab = offline_lab()

    def test_scan_and_timing(self):
        compiled = self.lab.compile(build_rf())
        self.assertEqual(
            [p.coordinates["duration_s"] for p in compiled.points], gate_times()
        )
        plan = compiled.camera_plan("science")
        self.assertEqual(plan["execution"]["averaging_mode"], "sequential")
        self.assertEqual(
            (plan["total_shots"], plan["total_images"], plan["total_clear"]),
            (600, 1200, 600),
        )
        for p, layout in zip(compiled.points, plan["points"], strict=True):
            self.assertEqual(
                [(s["kind"], s["label"]) for s in layout["frames"]],
                [("clear", "clear"), ("image", "pre"), ("image", "post")],
            )
            self.assertEqual(
                [round(s["width_s"] * 1e9) for s in layout["frames"]],
                [1_000_000, 51_006_368, 51_006_368],
            )
            width = round(p.coordinates["duration_s"] * 1e9)
            events = [
                (ev.kind, ev.signal, ev.start_mu // 5) for ev in p.physical_events
            ]
            expected = (
                [
                    ("ttl_on", "ttl_RF_Gate_Trig", 40_017_856),
                    ("ttl_off", "ttl_RF_Gate_Trig", 40_017_856 + width),
                ]
                if width
                else []
            )
            self.assertEqual(events, expected)
        native = compiled.metadata["native_artiq"]
        self.assertEqual(native["source_audit"]["status"], "passed")
        self.assertEqual(native["points"][0]["timed"][0]["duration_mu"], 20_017_856)
        self.assertEqual(native["points"][0]["suffix"][0]["duration_mu"], 60_000_000)
        self.assertNotIn("scheduler", native["package"]["resources"])
        self.assertNotIn("ttl_RF_Gate_Trig", native["package"]["resources"])
        self.assertEqual(native["package"]["lifecycle"]["after_shot"], [])
        self.assertEqual(
            [c["component_method"] for c in native["points"][0]["tail"]],
            ["blowaway", "ramp_and_settle", "image", "restore", "initialization"],
        )

    def test_parameter_snapshot(self):
        s = Settings()
        s.mot["T_compress"] = 0.120
        s.mot["f_SWAP_start"] = 93e6
        s.imaging["duration"] = 0.04
        s.trap["imaging_v"] = 3.8
        exp = build_rf(settings=s, widths=[0.0])
        s.mot["T_compress"] = 0.130
        c = self.lab.compile(exp)
        native = c.metadata["native_artiq"]
        cfg = native["package"]["components"]["atoms"]["build_kwargs"]
        self.assertEqual(cfg["mot"]["T_compress"], 0.120)
        self.assertEqual(cfg["mot"]["f_SWAP_start"], 93e6)
        self.assertEqual(cfg["camera_width_mu"], 41_006_368)
        self.assertEqual(native["points"][0]["prefix"][2]["args"][0], 3.8)
        self.assertEqual(Settings().mot["T_compress"], 0.100)

    def test_invalid_working_points(self):
        for group, k, v in [
            ("mot", "f_SWAP_end", 90e6),
            ("mot", "T_compress", 0.005),
            ("imaging", "duration", 0.050000001),
            ("trap", "ramp_duration", 0.050000001),
            ("blowaway", "amplitude", 2.0),
            ("mot", "typo", 0.0),
        ]:
            s = Settings()
            getattr(s, group)[k] = v
            with self.subTest(k=k), self.assertRaises(ValueError):
                build_rf(settings=s)
        for kw in [
            {"eom_hz": [0, 1.0]},
            {"vpp": [-0.2]},
            {"widths": [0.5e-9]},
            {
                "camera_profile": {
                    "exposure_control": "trigger_width",
                    "trigger_polarity": "positive",
                    "min_rearm_s": 0.105,
                }
            },
        ]:
            with self.assertRaises(ValueError):
                build_rf(**kw)

    def test_offline_and_zero_output(self):
        c = self.lab.compile(build_rf(eom_hz=[0.0], vpp=[0.0], widths=[0.0, 491.75e-6]))
        calls = list(c.preview_host_calls())
        self.assertEqual(len(calls), 2)  # offline guard then RF, no SynthHD
        with self.assertRaises(RuntimeError):
            c._call_bindings[calls[0]["id"]]()
        self.assertFalse(any(p.physical_events for p in c.points))
        self.assertEqual(c.points[1].duration_mu - c.points[0].duration_mu, 491750 * 5)

    @patch("tweezer_dsl.rf.sleep")
    def test_host_callbacks_and_cleanup(self, sleep):
        rigol, synth, session = Mock(), Mock(), Mock()
        synth.read_channel.return_value = (4.45342e9, 2.0)

        def fake_session(compiled):
            self.assertFalse(rigol.mock_calls or synth.mock_calls)
            for event in compiled.preview_host_calls():
                compiled._call_bindings[event["id"]](*event["args"], **event["kwargs"])
            raise RuntimeError("stop test")

        session.run.side_effect = fake_session
        with self.assertRaisesRegex(RuntimeError, "stop test"):
            run_rf(
                self.lab,
                session,
                rigol=rigol,
                synthhd=synth,
                eom_hz=[4.45342e9, 4.45343e9],
                vpp=[0.0, 1.346],
                widths=[0.0, 0.0001],
                shots=2,
                camera_profile={
                    "trigger_polarity": "positive",
                    "exposure_control": "trigger_width",
                },
            )
        self.assertEqual(synth.read_channel.call_count, 2)
        synth.configure.assert_called_once_with(0, 4.45343e9, 2.0)
        sleep.assert_called_once_with(0.1)
        self.assertEqual(rigol.arm.call_count, 2)
        self.assertEqual(rigol.disarm.call_count, 3)
        self.assertEqual(rigol.mock_calls[-1][0], "disarm")

    def test_archive_association(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            info = {
                "run_id": "mock",
                "experiment": "rf_probe2_eom",
                "status": "complete",
                "association": "ordered_count_matched",
                "received_frames": 3,
                "saved_images": 2,
                "clear_frames": 1,
            }
            receipt = {
                "hardware_status": "completed",
                "run_id": "mock",
                "camera_receipt": dict(info, manifest="info.json"),
                "completed_shots": [{"shot": 0, "point": 0}],
            }
            (root / "execution_receipt.json").write_text(json.dumps(receipt))
            (root / "info.json").write_text(
                json.dumps(dict(info, raw_directory=".", frame_index="frames"))
            )
            rows = []
            for slot, label in enumerate(["clear", "pre", "post"]):
                record = {
                    "point": 0,
                    "shot": 0,
                    "attempt": 1,
                    "label": label,
                    "slot": slot,
                    "kind": "image" if slot else "clear",
                    "coordinates": {"duration_s": 0.0},
                }
                rows.append(
                    json.dumps(
                        {
                            "sequence": slot + 1,
                            "observed": {"received_index": slot + 1},
                            "planned": record,
                            "raw_candidate": label + ".tif",
                        }
                    )
                )
                if slot:
                    (root / (label + ".tif")).touch()
            (root / "frames").write_text("\n".join(rows))
            self.assertEqual(image_pairs(root)[0]["post"], root / "post.tif")
            (root / "frames").write_text("\n".join([rows[0], rows[2], rows[1]]))
            with self.assertRaises(ValueError):
                image_pairs(root)
            (root / "frames").write_text("\n".join(rows[:-1]))
            with self.assertRaises(ValueError):
                image_pairs(root)


if __name__ == "__main__":
    main()
