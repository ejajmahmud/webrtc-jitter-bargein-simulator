"""CLI entrypoint for webrtc-jitter-bargein-simulator."""
import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .core import WebRtcSimError, simulate_webrtc_session


def _demo_payloads() -> List[Dict[str, Any]]:
    return [
        {
            "config": {"frame_ms": 20, "min_jitter_ms": 20, "max_jitter_ms": 140, "ttat_budget_ms": 550.0, "bargein_budget_ms": 220.0},
            "packets": [
                {"seq": 1, "sent_ms": 0.0, "arrival_ms": 25.0},
                {"seq": 2, "sent_ms": 20.0, "arrival_ms": 48.0},
                {"seq": 3, "sent_ms": 40.0, "arrival_ms": 67.0},
                {"seq": 4, "sent_ms": 60.0, "arrival_ms": 88.0},
            ],
            "turns": [
                {
                    "turn_id": "clean-turn",
                    "user_speech_end_ms": 1000.0,
                    "vad_silence_ms": 180.0,
                    "rtt_ms": 42.0,
                    "server_ttfb_ms": 185.0,
                    "bargein_at_ms": 1500.0,
                    "cancel_ack_ms": 1580.0,
                    "audio_drain_ms": 20.0,
                }
            ],
        },
        {
            "config": {"frame_ms": 20, "min_jitter_ms": 20, "max_jitter_ms": 180, "ttat_budget_ms": 500.0, "bargein_budget_ms": 180.0, "max_loss_ratio": 0.1},
            "packets": [
                {"seq": 1, "sent_ms": 0.0, "arrival_ms": 20.0},
                {"seq": 2, "sent_ms": 20.0, "arrival_ms": 20.0, "lost": True},
                {"seq": 3, "sent_ms": 40.0, "arrival_ms": 220.0},
            ],
            "turns": [
                {
                    "turn_id": "jitter-spike-turn",
                    "user_speech_end_ms": 1200.0,
                    "vad_silence_ms": 240.0,
                    "rtt_ms": 95.0,
                    "server_ttfb_ms": 260.0,
                    "bargein_at_ms": 2100.0,
                    "cancel_ack_ms": 2310.0,
                    "audio_drain_ms": 40.0,
                }
            ],
        },
    ]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="webrtc-jitter-bargein-simulator",
        description="Simulate WebRTC adaptive jitter buffer depth, T-TAT, and barge-in cancellation latency.",
    )
    parser.add_argument("--demo", action="store_true", help="Run built-in healthy and jitter-spike demos")
    parser.add_argument("--input", type=str, help="Path to JSON simulation payload")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    if args.demo:
        reports = [simulate_webrtc_session(p).to_dict() for p in _demo_payloads()]
        if args.json:
            print(json.dumps({"demo": True, "reports": reports}, indent=2))
        else:
            for idx, rep in enumerate(reports, start=1):
                print(
                    f"demo[{idx}] valid={rep['valid']} p95_ttat_ms={rep['p95_ttat_ms']} "
                    f"max_bargein_ms={rep['max_bargein_cancel_ms']} plc_ratio={rep['jitter_stats']['plc_ratio']}"
                )
        return 0

    if not args.input:
        parser.error("Provide --input <path> or --demo")

    try:
        payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
        report = simulate_webrtc_session(payload)
    except (OSError, json.JSONDecodeError, WebRtcSimError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(
            f"valid={report.valid} p50_ttat_ms={report.p50_ttat_ms:.1f} "
            f"p95_ttat_ms={report.p95_ttat_ms:.1f} max_bargein_ms={report.max_bargein_cancel_ms:.1f}"
        )
        for f in report.findings:
            print(f"[{f.severity}] {f.code} ({f.target}): {f.message}")
    return 0 if report.valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
