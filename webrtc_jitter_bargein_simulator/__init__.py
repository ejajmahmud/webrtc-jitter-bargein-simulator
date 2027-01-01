"""WebRTC UDP jitter buffer, T-TAT, VAD threshold, and barge-in latency simulator."""
from .core import (
    AdaptiveJitterBuffer,
    JitterBufferStats,
    JitterConfig,
    PacketSample,
    SimFinding,
    TurnInteraction,
    TurnOutcome,
    WebRtcSimError,
    WebRtcSimReport,
    simulate_webrtc_session,
)

__version__ = "0.1.0"
__all__ = [
    "AdaptiveJitterBuffer",
    "JitterBufferStats",
    "JitterConfig",
    "PacketSample",
    "SimFinding",
    "TurnInteraction",
    "TurnOutcome",
    "WebRtcSimError",
    "WebRtcSimReport",
    "simulate_webrtc_session",
]
