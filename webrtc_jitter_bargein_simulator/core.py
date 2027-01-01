"""Core WebRTC jitter estimation, T-TAT modeling, and barge-in cancellation simulator."""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence


class WebRtcSimError(ValueError):
    """Raised when WebRTC simulation configuration or session events are invalid."""


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (pct / 100.0)
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return ordered[lo] + (ordered[hi] - ordered[lo]) * frac


@dataclass(frozen=True)
class JitterConfig:
    """Configuration parameters for adaptive jitter buffering and SLA budgets."""

    frame_ms: float = 20.0
    min_jitter_ms: float = 20.0
    max_jitter_ms: float = 160.0
    initial_jitter_ms: float = 40.0
    vad_min_silence_ms: float = 120.0
    vad_max_silence_ms: float = 600.0
    ttat_budget_ms: float = 600.0
    bargein_budget_ms: float = 220.0
    max_loss_ratio: float = 0.05

    def __post_init__(self) -> None:
        if self.frame_ms <= 0:
            raise WebRtcSimError("frame_ms must be positive")
        if self.min_jitter_ms <= 0 or self.max_jitter_ms < self.min_jitter_ms:
            raise WebRtcSimError("jitter bounds must satisfy 0 < min_jitter_ms <= max_jitter_ms")
        if not (self.min_jitter_ms <= self.initial_jitter_ms <= self.max_jitter_ms):
            raise WebRtcSimError("initial_jitter_ms must lie within [min_jitter_ms, max_jitter_ms]")
        if self.ttat_budget_ms <= 0 or self.bargein_budget_ms <= 0:
            raise WebRtcSimError("SLA latency budgets must be positive")
        if not (0.0 <= self.max_loss_ratio <= 1.0):
            raise WebRtcSimError("max_loss_ratio must be in [0.0, 1.0]")


@dataclass(frozen=True)
class PacketSample:
    """Single UDP/RTP audio packet arrival event."""

    seq: int
    sent_ms: float
    arrival_ms: float
    lost: bool = False


@dataclass(frozen=True)
class TurnInteraction:
    """Voice turn timing and optional mid-response user barge-in event."""

    turn_id: str
    user_speech_end_ms: float
    vad_silence_ms: float
    rtt_ms: float
    server_ttfb_ms: float
    bargein_at_ms: Optional[float] = None
    cancel_ack_ms: Optional[float] = None
    audio_drain_ms: float = 20.0


@dataclass(frozen=True)
class JitterBufferStats:
    """Aggregated adaptive jitter buffer and packet loss statistics."""

    total_packets: int
    lost_packets: int
    late_packets: int
    reordered_packets: int
    plc_ratio: float
    rfc3550_jitter_ms: float
    final_depth_ms: float
    peak_depth_ms: float
    mean_depth_ms: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total_packets": self.total_packets,
            "lost_packets": self.lost_packets,
            "late_packets": self.late_packets,
            "reordered_packets": self.reordered_packets,
            "plc_ratio": round(self.plc_ratio, 6),
            "rfc3550_jitter_ms": round(self.rfc3550_jitter_ms, 3),
            "final_depth_ms": round(self.final_depth_ms, 3),
            "peak_depth_ms": round(self.peak_depth_ms, 3),
            "mean_depth_ms": round(self.mean_depth_ms, 3),
        }


@dataclass(frozen=True)
class TurnOutcome:
    """Simulated turn-around time and barge-in interruption result for one turn."""

    turn_id: str
    ttat_ms: float
    ttat_within_budget: bool
    bargein_cancel_ms: Optional[float]
    bargein_spill_ms: Optional[float]
    bargein_within_budget: Optional[bool]
    jitter_depth_ms: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "turn_id": self.turn_id,
            "ttat_ms": round(self.ttat_ms, 3),
            "ttat_within_budget": self.ttat_within_budget,
            "bargein_cancel_ms": None if self.bargein_cancel_ms is None else round(self.bargein_cancel_ms, 3),
            "bargein_spill_ms": None if self.bargein_spill_ms is None else round(self.bargein_spill_ms, 3),
            "bargein_within_budget": self.bargein_within_budget,
            "jitter_depth_ms": round(self.jitter_depth_ms, 3),
        }


@dataclass(frozen=True)
class SimFinding:
    """Diagnostic warning or error raised during simulation."""

    code: str
    severity: str
    target: str
    message: str

    def to_dict(self) -> Dict[str, str]:
        return {
            "code": self.code,
            "severity": self.severity,
            "target": self.target,
            "message": self.message,
        }


@dataclass(frozen=True)
class WebRtcSimReport:
    """Complete WebRTC jitter buffer and barge-in simulation report."""

    valid: bool
    jitter_stats: JitterBufferStats
    turns: List[TurnOutcome]
    p50_ttat_ms: float
    p95_ttat_ms: float
    max_bargein_cancel_ms: float
    findings: List[SimFinding] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "valid": self.valid,
            "jitter_stats": self.jitter_stats.to_dict(),
            "turns": [t.to_dict() for t in self.turns],
            "p50_ttat_ms": round(self.p50_ttat_ms, 3),
            "p95_ttat_ms": round(self.p95_ttat_ms, 3),
            "max_bargein_cancel_ms": round(self.max_bargein_cancel_ms, 3),
            "findings": [f.to_dict() for f in self.findings],
        }


class AdaptiveJitterBuffer:
    """RFC 3550 interarrival jitter estimator and adaptive playout depth tracker."""

    def __init__(self, config: JitterConfig) -> None:
        self.config = config
        self.depth_ms = config.initial_jitter_ms
        self._jitter_est = 0.0
        self._prev_sent: Optional[float] = None
        self._prev_arrival: Optional[float] = None
        self._base_transit: Optional[float] = None
        self._max_seq = -1
        self.total_packets = 0
        self.lost_packets = 0
        self.late_packets = 0
        self.reordered_packets = 0
        self._depth_samples: List[float] = [config.initial_jitter_ms]

    def ingest(self, pkt: PacketSample) -> bool:
        """Process one RTP packet arrival; returns True if playable in time."""
        self.total_packets += 1
        if pkt.seq < self._max_seq:
            self.reordered_packets += 1
        else:
            self._max_seq = pkt.seq

        if pkt.lost:
            self.lost_packets += 1
            self.depth_ms = min(self.config.max_jitter_ms, self.depth_ms + self.config.frame_ms * 0.5)
            self._depth_samples.append(self.depth_ms)
            return False

        transit = pkt.arrival_ms - pkt.sent_ms
        if self._base_transit is None or transit < self._base_transit:
            self._base_transit = transit

        if self._prev_sent is not None and self._prev_arrival is not None:
            d = abs((pkt.arrival_ms - self._prev_arrival) - (pkt.sent_ms - self._prev_sent))
            self._jitter_est += (d - self._jitter_est) / 16.0

        self._prev_sent = pkt.sent_ms
        self._prev_arrival = pkt.arrival_ms

        rel_delay = transit - (self._base_transit if self._base_transit is not None else transit)
        target = max(self.config.min_jitter_ms, min(self.config.max_jitter_ms, 2.5 * self._jitter_est + self.config.frame_ms))
        playable = rel_delay <= self.depth_ms
        if not playable:
            self.late_packets += 1
            self.depth_ms = min(
                self.config.max_jitter_ms,
                max(self.depth_ms + self.config.frame_ms, rel_delay + 2.0 * self.config.frame_ms),
            )
        else:
            # Smooth exponential adaptation toward target depth
            self.depth_ms = max(self.config.min_jitter_ms, min(self.config.max_jitter_ms, self.depth_ms * 0.85 + target * 0.15))

        self._depth_samples.append(self.depth_ms)
        return playable

    def stats(self) -> JitterBufferStats:
        concealed = self.lost_packets + self.late_packets
        plc_ratio = (concealed / self.total_packets) if self.total_packets > 0 else 0.0
        return JitterBufferStats(
            total_packets=self.total_packets,
            lost_packets=self.lost_packets,
            late_packets=self.late_packets,
            reordered_packets=self.reordered_packets,
            plc_ratio=plc_ratio,
            rfc3550_jitter_ms=self._jitter_est,
            final_depth_ms=self.depth_ms,
            peak_depth_ms=max(self._depth_samples),
            mean_depth_ms=sum(self._depth_samples) / len(self._depth_samples),
        )


def _parse_config(raw: Any) -> JitterConfig:
    if raw is None:
        return JitterConfig()
    if not isinstance(raw, dict):
        raise WebRtcSimError("config must be a JSON object")
    return JitterConfig(
        frame_ms=float(raw.get("frame_ms", 20.0)),
        min_jitter_ms=float(raw.get("min_jitter_ms", 20.0)),
        max_jitter_ms=float(raw.get("max_jitter_ms", 160.0)),
        initial_jitter_ms=float(raw.get("initial_jitter_ms", 40.0)),
        vad_min_silence_ms=float(raw.get("vad_min_silence_ms", 120.0)),
        vad_max_silence_ms=float(raw.get("vad_max_silence_ms", 600.0)),
        ttat_budget_ms=float(raw.get("ttat_budget_ms", 600.0)),
        bargein_budget_ms=float(raw.get("bargein_budget_ms", 220.0)),
        max_loss_ratio=float(raw.get("max_loss_ratio", 0.05)),
    )


def _parse_packets(raw_packets: Any) -> List[PacketSample]:
    if not isinstance(raw_packets, list):
        raise WebRtcSimError("packets must be a list")
    parsed: List[PacketSample] = []
    for idx, item in enumerate(raw_packets):
        if not isinstance(item, dict):
            raise WebRtcSimError(f"packets[{idx}] must be an object")
        seq = item.get("seq")
        sent_ms = item.get("sent_ms")
        arrival_ms = item.get("arrival_ms")
        lost = bool(item.get("lost", False))
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
            raise WebRtcSimError(f"packets[{idx}].seq must be a non-negative integer")
        if not _is_num(sent_ms) or sent_ms < 0:
            raise WebRtcSimError(f"packets[{idx}].sent_ms must be non-negative")
        if not lost and (not _is_num(arrival_ms) or arrival_ms < sent_ms):
            raise WebRtcSimError(f"packets[{idx}].arrival_ms must be >= sent_ms for received packets")
        parsed.append(
            PacketSample(
                seq=seq,
                sent_ms=float(sent_ms),
                arrival_ms=float(arrival_ms if arrival_ms is not None else sent_ms),
                lost=lost,
            )
        )
    return parsed


def _parse_turns(raw_turns: Any) -> List[TurnInteraction]:
    if not isinstance(raw_turns, list):
        raise WebRtcSimError("turns must be a list")
    parsed: List[TurnInteraction] = []
    for idx, item in enumerate(raw_turns):
        if not isinstance(item, dict):
            raise WebRtcSimError(f"turns[{idx}] must be an object")
        turn_id = str(item.get("turn_id", "")).strip()
        if not turn_id:
            raise WebRtcSimError(f"turns[{idx}].turn_id must be a non-empty string")
        for key in ("user_speech_end_ms", "vad_silence_ms", "rtt_ms", "server_ttfb_ms"):
            val = item.get(key)
            if not _is_num(val) or val < 0:
                raise WebRtcSimError(f"turns[{idx}].{key} must be a non-negative number")
        barge_at = item.get("bargein_at_ms")
        cancel_ack = item.get("cancel_ack_ms")
        drain = item.get("audio_drain_ms", 20.0)
        if barge_at is not None and (not _is_num(barge_at) or barge_at < 0):
            raise WebRtcSimError(f"turns[{idx}].bargein_at_ms must be non-negative")
        if cancel_ack is not None and (not _is_num(cancel_ack) or cancel_ack < 0):
            raise WebRtcSimError(f"turns[{idx}].cancel_ack_ms must be non-negative")
        if barge_at is not None and cancel_ack is not None and float(cancel_ack) < float(barge_at):
            raise WebRtcSimError(f"turns[{idx}].cancel_ack_ms cannot precede bargein_at_ms")
        if not _is_num(drain) or drain < 0:
            raise WebRtcSimError(f"turns[{idx}].audio_drain_ms must be non-negative")
        parsed.append(
            TurnInteraction(
                turn_id=turn_id,
                user_speech_end_ms=float(item["user_speech_end_ms"]),
                vad_silence_ms=float(item["vad_silence_ms"]),
                rtt_ms=float(item["rtt_ms"]),
                server_ttfb_ms=float(item["server_ttfb_ms"]),
                bargein_at_ms=None if barge_at is None else float(barge_at),
                cancel_ack_ms=None if cancel_ack is None else float(cancel_ack),
                audio_drain_ms=float(drain),
            )
        )
    return parsed


def simulate_webrtc_session(payload: Dict[str, Any]) -> WebRtcSimReport:
    """Simulate a WebRTC voice session covering jitter buffering, T-TAT, and barge-in cancellation."""
    if not isinstance(payload, dict):
        raise WebRtcSimError("payload must be a JSON object")

    config = _parse_config(payload.get("config"))
    packets = _parse_packets(payload.get("packets", []))
    turns = _parse_turns(payload.get("turns", []))
    if not packets and not turns:
        raise WebRtcSimError("payload must provide at least one packet or turn")

    jitter_buf = AdaptiveJitterBuffer(config)
    for pkt in packets:
        jitter_buf.ingest(pkt)
    j_stats = jitter_buf.stats()

    findings: List[SimFinding] = []
    if j_stats.plc_ratio > config.max_loss_ratio:
        findings.append(
            SimFinding(
                "PLC_LOSS_EXCEEDED",
                "error",
                "jitter_buffer",
                f"Concealed packet ratio {j_stats.plc_ratio:.3f} exceeds max_loss_ratio {config.max_loss_ratio:.3f}",
            )
        )

    turn_outcomes: List[TurnOutcome] = []
    ttat_values: List[float] = []
    bargein_cancels: List[float] = []

    for turn in turns:
        if turn.vad_silence_ms < config.vad_min_silence_ms:
            findings.append(
                SimFinding(
                    "VAD_CUTOFF_RISK",
                    "warning",
                    turn.turn_id,
                    f"VAD silence {turn.vad_silence_ms:.1f}ms is below minimum {config.vad_min_silence_ms:.1f}ms",
                )
            )
        elif turn.vad_silence_ms > config.vad_max_silence_ms:
            findings.append(
                SimFinding(
                    "VAD_WAIT_EXCESSIVE",
                    "warning",
                    turn.turn_id,
                    f"VAD silence {turn.vad_silence_ms:.1f}ms exceeds max {config.vad_max_silence_ms:.1f}ms",
                )
            )

        ttat_ms = turn.vad_silence_ms + turn.rtt_ms + turn.server_ttfb_ms + j_stats.final_depth_ms
        ttat_values.append(ttat_ms)
        ttat_ok = ttat_ms <= config.ttat_budget_ms
        if not ttat_ok:
            findings.append(
                SimFinding(
                    "TTAT_BUDGET_EXCEEDED",
                    "error",
                    turn.turn_id,
                    f"Turn-around time {ttat_ms:.1f}ms exceeds budget {config.ttat_budget_ms:.1f}ms",
                )
            )

        bargein_cancel: Optional[float] = None
        bargein_spill: Optional[float] = None
        bargein_ok: Optional[bool] = None
        if turn.bargein_at_ms is not None:
            ack_delay = (turn.cancel_ack_ms - turn.bargein_at_ms) if turn.cancel_ack_ms is not None else (turn.rtt_ms + turn.audio_drain_ms)
            bargein_cancel = ack_delay + turn.audio_drain_ms
            bargein_spill = min(j_stats.final_depth_ms, bargein_cancel)
            bargein_cancels.append(bargein_cancel)
            bargein_ok = bargein_cancel <= config.bargein_budget_ms
            if not bargein_ok:
                findings.append(
                    SimFinding(
                        "BARGEIN_CANCEL_SLOW",
                        "error",
                        turn.turn_id,
                        f"Barge-in cancel latency {bargein_cancel:.1f}ms exceeds budget {config.bargein_budget_ms:.1f}ms",
                    )
                )

        turn_outcomes.append(
            TurnOutcome(
                turn_id=turn.turn_id,
                ttat_ms=ttat_ms,
                ttat_within_budget=ttat_ok,
                bargein_cancel_ms=bargein_cancel,
                bargein_spill_ms=bargein_spill,
                bargein_within_budget=bargein_ok,
                jitter_depth_ms=j_stats.final_depth_ms,
            )
        )

    has_error = any(f.severity == "error" for f in findings)
    return WebRtcSimReport(
        valid=not has_error,
        jitter_stats=j_stats,
        turns=turn_outcomes,
        p50_ttat_ms=_percentile(ttat_values, 50.0),
        p95_ttat_ms=_percentile(ttat_values, 95.0),
        max_bargein_cancel_ms=max(bargein_cancels) if bargein_cancels else 0.0,
        findings=findings,
    )
