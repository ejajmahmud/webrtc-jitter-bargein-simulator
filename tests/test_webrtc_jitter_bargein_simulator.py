import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from webrtc_jitter_bargein_simulator import (
    AdaptiveJitterBuffer,
    JitterConfig,
    PacketSample,
    WebRtcSimError,
    __version__,
    simulate_webrtc_session,
)
from webrtc_jitter_bargein_simulator.cli import main


class TestWebRtcJitterBargeinSimulator(unittest.TestCase):
    def test_version_and_clean_session(self):
        self.assertEqual(__version__, "0.1.0")
        rep = simulate_webrtc_session(
            {
                "config": {"ttat_budget_ms": 500.0, "bargein_budget_ms": 200.0},
                "packets": [
                    {"seq": 1, "sent_ms": 0, "arrival_ms": 22},
                    {"seq": 2, "sent_ms": 20, "arrival_ms": 43},
                    {"seq": 3, "sent_ms": 40, "arrival_ms": 62},
                ],
                "turns": [
                    {
                        "turn_id": "t1",
                        "user_speech_end_ms": 500,
                        "vad_silence_ms": 150,
                        "rtt_ms": 40,
                        "server_ttfb_ms": 180,
                        "bargein_at_ms": 900,
                        "cancel_ack_ms": 970,
                        "audio_drain_ms": 20,
                    }
                ],
            }
        )
        self.assertTrue(rep.valid)
        self.assertEqual(rep.jitter_stats.lost_packets, 0)
        self.assertEqual(rep.turns[0].bargein_cancel_ms, 90.0)
        self.assertTrue(rep.turns[0].ttat_within_budget)

    def test_jitter_spike_and_packet_loss_detection(self):
        buf = AdaptiveJitterBuffer(JitterConfig(frame_ms=20, min_jitter_ms=20, max_jitter_ms=160, initial_jitter_ms=40))
        self.assertTrue(buf.ingest(PacketSample(seq=1, sent_ms=0, arrival_ms=20)))
        self.assertFalse(buf.ingest(PacketSample(seq=2, sent_ms=20, arrival_ms=20, lost=True)))
        self.assertFalse(buf.ingest(PacketSample(seq=3, sent_ms=40, arrival_ms=190)))
        self.assertTrue(buf.ingest(PacketSample(seq=2, sent_ms=20, arrival_ms=195)))
        stats = buf.stats()
        self.assertEqual(stats.lost_packets, 1)
        self.assertEqual(stats.late_packets, 1)
        self.assertEqual(stats.reordered_packets, 1)
        self.assertGreater(stats.final_depth_ms, 40.0)

    def test_budget_violations_trigger_errors(self):
        rep = simulate_webrtc_session(
            {
                "config": {"ttat_budget_ms": 350.0, "bargein_budget_ms": 100.0},
                "packets": [{"seq": 1, "sent_ms": 0, "arrival_ms": 20}],
                "turns": [
                    {
                        "turn_id": "slow-turn",
                        "user_speech_end_ms": 100,
                        "vad_silence_ms": 200,
                        "rtt_ms": 80,
                        "server_ttfb_ms": 200,
                        "bargein_at_ms": 700,
                        "cancel_ack_ms": 820,
                        "audio_drain_ms": 20,
                    }
                ],
            }
        )
        self.assertFalse(rep.valid)
        codes = {f.code for f in rep.findings}
        self.assertIn("TTAT_BUDGET_EXCEEDED", codes)
        self.assertIn("BARGEIN_CANCEL_SLOW", codes)

    def test_invalid_inputs(self):
        with self.assertRaises(WebRtcSimError):
            simulate_webrtc_session({"packets": [], "turns": []})
        with self.assertRaises(WebRtcSimError):
            JitterConfig(min_jitter_ms=100, max_jitter_ms=50)
        with self.assertRaises(WebRtcSimError):
            simulate_webrtc_session(
                {"turns": [{"turn_id": "t", "user_speech_end_ms": 10, "vad_silence_ms": 50, "rtt_ms": 10, "server_ttfb_ms": 10, "bargein_at_ms": 200, "cancel_ack_ms": 150}]}
            )

    def test_cli_demo_and_input(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["--demo", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["reports"][0]["valid"])
        self.assertFalse(data["reports"][1]["valid"])

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sim.json"
            p.write_text(
                json.dumps(
                    {
                        "packets": [{"seq": 1, "sent_ms": 0, "arrival_ms": 15}],
                        "turns": [{"turn_id": "t1", "user_speech_end_ms": 500, "vad_silence_ms": 150, "rtt_ms": 30, "server_ttfb_ms": 120}],
                    }
                ),
                encoding="utf-8",
            )
            out = io.StringIO()
            with redirect_stdout(out):
                rc2 = main(["--input", str(p), "--json"])
            self.assertEqual(rc2, 0)
            self.assertTrue(json.loads(out.getvalue())["valid"])
