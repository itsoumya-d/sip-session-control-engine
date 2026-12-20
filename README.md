# SIP Session Control Engine

A lightweight RFC 3261 Session Initiation Protocol (SIP) dialog state controller and SDP media session negotiator for real-time VoIP and telecom services.

## Overview
- **RFC 3261 Parser & Validator**: Parses SIP requests and responses (INVITE, 100 Trying, 180 Ringing, 200 OK, ACK, BYE) and validates dialog headers (Call-ID, CSeq, From, To, Via).
- **SDP Codec Negotiation**: Matches audio payload formats (Opus, G.711 PCMU/PCMA) and establishes RTP media endpoints.
- **Dialog Lifecycle Controller**: Enforces strict RFC 3261 dialog state transitions (Early, Confirmed, Terminated) and transaction timeouts.
- **AI Voice Agent & Contact Centre Handover**: Real-time intent classification, caller sentiment tracking, speech recognition confidence evaluation, and deterministic human agent handover via SIP `REFER` transfer payloads when frustration or low confidence is detected.

## Quick Start

```bash
pip install -r requirements.txt
pytest -v
```

## Video Workload Profiler & Regression Checks

`VideoWorkloadProfiler` (`src/sip_engine/video_workload_profiler.py`) evaluates batched video rendering and real-time media traces (`avatar_render`, `video_translate`, `realtime_rtc`) against p95 latency budgets, minimum GPU utilization, VRAM ceilings, regression percentages, and bounded queue back-pressure (`max_queue_depth`).

```bash
python3 -c "from src.sip_engine import evaluate_video_workload_suite; print(evaluate_video_workload_suite())"
```

Measured on the 12-case workload suite (`pytest -v tests/test_video_workload_profiler.py`, `6/6` passing): unbatched p95 **`46.0 ms`** -> batched p95 **`16.5 ms`**; mean-only baseline **`3 / 12`** -> `VideoWorkloadProfiler` **`12 / 12`** regression, VRAM, GPU utilization, and back-pressure checks caught.

### Workload Profiler Limits
- Evaluates deterministic per-frame latency, GPU utilization, and VRAM telemetry records or pluggable `telemetry_probe` callbacks synchronously in memory; live NVML/Nsight hardware counters and CUDA kernel profiling must be supplied by the caller's `telemetry_probe`.
