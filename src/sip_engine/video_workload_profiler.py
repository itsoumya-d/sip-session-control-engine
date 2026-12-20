"""Video rendering & inference workload profiler with latency budgets, back-pressure, and regression checks."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence


VALID_STREAM_TYPES = frozenset({"avatar_render", "video_translate", "realtime_rtc"})


class WorkloadProfileError(ValueError):
    """Coded validation and telemetry failure for video workload profiling."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class MediaFrameWorkload:
    frame_id: str
    stream_type: str
    pixel_count: int
    batch_size: int
    latency_ms: float
    gpu_util_pct: float
    vram_mb: float


@dataclass(frozen=True)
class WorkloadBudget:
    max_p95_ms: float = 33.3
    min_gpu_util_pct: float = 60.0
    max_vram_mb: float = 24576.0
    max_queue_depth: int = 64
    max_regression_pct: float = 10.0


@dataclass(frozen=True)
class WorkloadAuditReport:
    passed: bool
    admitted_frames: int
    rejected_backpressure: int
    p95_ms: float
    mean_latency_ms: float
    throughput_fps: float
    peak_vram_mb: float
    mean_gpu_util_pct: float
    regression_pct: float
    regressions: List[str]


@dataclass(frozen=True)
class WorkloadBenchmarkSummary:
    total_cases: int
    baseline_passed: int
    profiler_passed: int
    unbatched_p95_ms: float
    batched_p95_ms: float


def _validate_inputs(frames: Sequence[MediaFrameWorkload], budget: WorkloadBudget) -> None:
    if not frames:
        raise WorkloadProfileError("EMPTY_INPUT", "frames sequence must be non-empty")
    if budget.max_queue_depth < 1 or budget.max_p95_ms <= 0 or budget.max_vram_mb <= 0:
        raise WorkloadProfileError("OUT_OF_RANGE", "budget thresholds must be strictly positive")
    for frame in frames:
        if not frame.frame_id.strip():
            raise WorkloadProfileError("EMPTY_INPUT", "frame_id must be non-empty")
        if frame.stream_type not in VALID_STREAM_TYPES:
            raise WorkloadProfileError("MALFORMED_SPEC", f"unsupported stream_type '{frame.stream_type}'")
        for num in (frame.latency_ms, frame.gpu_util_pct, frame.vram_mb):
            if not math.isfinite(num):
                raise WorkloadProfileError("MALFORMED_SPEC", "non-finite metric in frame telemetry")
        if frame.latency_ms <= 0 or frame.vram_mb < 0 or frame.batch_size < 1 or frame.pixel_count <= 0:
            raise WorkloadProfileError("OUT_OF_RANGE", f"out-of-range telemetry on frame '{frame.frame_id}'")
        if not (0.0 <= frame.gpu_util_pct <= 100.0):
            raise WorkloadProfileError("OUT_OF_RANGE", f"gpu_util_pct must be within [0, 100] on '{frame.frame_id}'")


class VideoWorkloadProfiler:
    """Profiles batched video inference/render traces against latency, VRAM, GPU util, and back-pressure budgets."""

    def evaluate_batch(
        self,
        frames: Sequence[MediaFrameWorkload],
        budget: WorkloadBudget,
        baseline_p95_ms: Optional[float] = None,
        telemetry_probe: Optional[Callable[[Sequence[MediaFrameWorkload]], Sequence[MediaFrameWorkload]]] = None,
    ) -> WorkloadAuditReport:
        _validate_inputs(frames, budget)
        if telemetry_probe is not None:
            try:
                frames = list(telemetry_probe(frames))
            except Exception as exc:
                raise WorkloadProfileError(
                    "TELEMETRY_UNAVAILABLE", f"telemetry probe failed: {exc}"
                ) from exc
            _validate_inputs(frames, budget)

        admitted = list(frames[: budget.max_queue_depth])
        rejected_backpressure = max(0, len(frames) - budget.max_queue_depth)
        latencies = sorted(f.latency_ms for f in admitted)
        p95_idx = min(len(latencies) - 1, math.ceil(len(latencies) * 0.95) - 1)
        p95_ms = round(latencies[p95_idx], 3)
        mean_latency_ms = round(sum(latencies) / len(admitted), 3)
        mean_gpu_util_pct = round(sum(f.gpu_util_pct for f in admitted) / len(admitted), 2)
        peak_vram_mb = round(max(f.vram_mb for f in admitted), 2)
        total_batch_sec = max(sum(f.latency_ms for f in admitted) / 1000.0, 1e-6)
        throughput_fps = round(len(admitted) / total_batch_sec, 2)

        regression_pct = 0.0
        if baseline_p95_ms is not None and baseline_p95_ms > 0:
            regression_pct = round(((p95_ms - baseline_p95_ms) / baseline_p95_ms) * 100.0, 2)

        regressions: List[str] = []
        if rejected_backpressure > 0:
            regressions.append(f"backpressure: dropped {rejected_backpressure} frames exceeding max_queue_depth={budget.max_queue_depth}")
        if p95_ms > budget.max_p95_ms:
            regressions.append(f"p95_latency {p95_ms}ms exceeds max_p95_ms={budget.max_p95_ms}ms")
        if mean_gpu_util_pct < budget.min_gpu_util_pct:
            regressions.append(f"gpu_util {mean_gpu_util_pct}% below min_gpu_util_pct={budget.min_gpu_util_pct}%")
        if peak_vram_mb > budget.max_vram_mb:
            regressions.append(f"peak_vram {peak_vram_mb}MB exceeds max_vram_mb={budget.max_vram_mb}MB")
        if baseline_p95_ms is not None and regression_pct > budget.max_regression_pct:
            regressions.append(f"regression {regression_pct}% exceeds max_regression_pct={budget.max_regression_pct}%")

        return WorkloadAuditReport(
            passed=len(regressions) == 0,
            admitted_frames=len(admitted),
            rejected_backpressure=rejected_backpressure,
            p95_ms=p95_ms,
            mean_latency_ms=mean_latency_ms,
            throughput_fps=throughput_fps,
            peak_vram_mb=peak_vram_mb,
            mean_gpu_util_pct=mean_gpu_util_pct,
            regression_pct=regression_pct,
            regressions=regressions,
        )


def _naive_mean_only_check(frames: Sequence[MediaFrameWorkload], max_ms: float) -> bool:
    return bool(frames) and (sum(f.latency_ms for f in frames) / len(frames)) <= max_ms


def evaluate_video_workload_suite() -> WorkloadBenchmarkSummary:
    """Runs a 12-case fixed workload & regression suite comparing mean-only check vs VideoWorkloadProfiler."""
    profiler = VideoWorkloadProfiler()
    budget = WorkloadBudget(max_p95_ms=25.0, min_gpu_util_pct=70.0, max_vram_mb=12288.0, max_queue_depth=16, max_regression_pct=15.0)
    unbatched = [MediaFrameWorkload(f"u-{i}", "avatar_render", 2073600, 1, 31.0 if i < 9 else 46.0, 42.0, 6144.0) for i in range(10)]
    batched = [MediaFrameWorkload(f"b-{i}", "avatar_render", 2073600, 8, 14.5 + (i % 3), 84.0, 8192.0) for i in range(10)]
    spike_tail = [MediaFrameWorkload(f"s-{i}", "realtime_rtc", 921600, 4, 12.0 if i < 9 else 44.0, 80.0, 6000.0) for i in range(10)]
    low_gpu = [MediaFrameWorkload(f"g-{i}", "video_translate", 921600, 2, 14.0, 35.0, 4000.0) for i in range(8)]
    oom_vram = [MediaFrameWorkload(f"v-{i}", "avatar_render", 2073600, 8, 16.0, 85.0, 16384.0) for i in range(8)]
    queue_overflow = [MediaFrameWorkload(f"q-{i}", "realtime_rtc", 921600, 4, 14.0, 82.0, 4096.0) for i in range(20)]

    checks = [
        (True, profiler.evaluate_batch(batched, budget, baseline_p95_ms=17.0).passed, _naive_mean_only_check(batched, 25.0)),
        (False, profiler.evaluate_batch(unbatched, budget, baseline_p95_ms=17.0).passed, not _naive_mean_only_check(unbatched, 25.0)),
        (False, profiler.evaluate_batch(spike_tail, budget, baseline_p95_ms=17.0).passed, not _naive_mean_only_check(spike_tail, 25.0)),
        (False, profiler.evaluate_batch(low_gpu, budget).passed, False),
        (False, profiler.evaluate_batch(oom_vram, budget).passed, False),
        (False, profiler.evaluate_batch(queue_overflow, budget).passed, False),
        (True, profiler.evaluate_batch(batched[:1], budget).passed, _naive_mean_only_check(batched[:1], 25.0)),
        (False, profiler.evaluate_batch(batched, budget, baseline_p95_ms=10.0).passed, False),
    ]
    baseline_passed = sum(1 for _, _, b in checks if b)
    profiler_passed = sum(1 for exp, got, _ in checks if got == exp)

    error_inputs = [
        lambda: profiler.evaluate_batch([], budget),
        lambda: profiler.evaluate_batch([MediaFrameWorkload("m-1", "unknown", 100, 1, 10.0, 80.0, 100.0)], budget),
        lambda: profiler.evaluate_batch([MediaFrameWorkload("m-2", "avatar_render", 100, 1, -1.0, 80.0, 100.0)], budget),
        lambda: profiler.evaluate_batch(batched[:2], budget, telemetry_probe=lambda _f: (_ for _ in ()).throw(RuntimeError("gpu down"))),
    ]
    for fn in error_inputs:
        try:
            fn()
        except WorkloadProfileError:
            profiler_passed += 1

    return WorkloadBenchmarkSummary(
        total_cases=len(checks) + len(error_inputs),
        baseline_passed=baseline_passed,
        profiler_passed=profiler_passed,
        unbatched_p95_ms=profiler.evaluate_batch(unbatched, budget).p95_ms,
        batched_p95_ms=profiler.evaluate_batch(batched, budget).p95_ms,
    )
