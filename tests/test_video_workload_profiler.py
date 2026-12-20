import pytest

from src.sip_engine.video_workload_profiler import (
    MediaFrameWorkload,
    VideoWorkloadProfiler,
    WorkloadBudget,
    WorkloadProfileError,
    evaluate_video_workload_suite,
)


def _sample_frames(count=12, latency_ms=14.0, gpu_util_pct=82.0, vram_mb=4096.0):
    return [
        MediaFrameWorkload(
            frame_id=f"f-{i}",
            stream_type="avatar_render" if i % 2 == 0 else "realtime_rtc",
            pixel_count=1920 * 1080,
            batch_size=8,
            latency_ms=latency_ms + (i % 3),
            gpu_util_pct=gpu_util_pct,
            vram_mb=vram_mb,
        )
        for i in range(count)
    ]


def test_1_normal_case_passes_within_latency_and_gpu_budget():
    profiler = VideoWorkloadProfiler()
    budget = WorkloadBudget(
        max_p95_ms=25.0,
        min_gpu_util_pct=60.0,
        max_vram_mb=16384.0,
        max_queue_depth=32,
        max_regression_pct=15.0,
    )
    report = profiler.evaluate_batch(_sample_frames(), budget, baseline_p95_ms=18.0)
    assert report.passed is True
    assert report.regressions == []
    assert report.admitted_frames == 12
    assert report.rejected_backpressure == 0
    assert report.p95_ms <= 25.0
    assert report.throughput_fps > 0.0


def test_2_empty_input_raises_coded_error():
    profiler = VideoWorkloadProfiler()
    budget = WorkloadBudget()
    with pytest.raises(WorkloadProfileError, match="frames"):
        profiler.evaluate_batch([], budget)


def test_3_malformed_input_rejects_bad_stream_type_and_nan():
    profiler = VideoWorkloadProfiler()
    budget = WorkloadBudget()
    bad_stream = [MediaFrameWorkload("f-1", "hologram_v9", 1000, 4, 10.0, 80.0, 1024.0)]
    with pytest.raises(WorkloadProfileError) as exc:
        profiler.evaluate_batch(bad_stream, budget)
    assert exc.value.code == "MALFORMED_SPEC"

    bad_lat = [MediaFrameWorkload("f-2", "avatar_render", 1000, 4, float("nan"), 80.0, 1024.0)]
    with pytest.raises(WorkloadProfileError) as exc2:
        profiler.evaluate_batch(bad_lat, budget)
    assert exc2.value.code == "MALFORMED_SPEC"


def test_4_boundary_value_and_backpressure_queue_cap():
    profiler = VideoWorkloadProfiler()
    budget = WorkloadBudget(
        max_p95_ms=20.0,
        min_gpu_util_pct=70.0,
        max_vram_mb=8192.0,
        max_queue_depth=8,
        max_regression_pct=10.0,
    )
    # Exact boundary at max_queue_depth=8 passes; 12 triggers back-pressure rejection without unbounded buffering
    exact = _sample_frames(count=8, latency_ms=18.0, gpu_util_pct=70.0, vram_mb=8192.0)
    ok_report = profiler.evaluate_batch(exact, budget, baseline_p95_ms=19.0)
    assert ok_report.passed is True
    assert ok_report.rejected_backpressure == 0

    over = _sample_frames(count=12, latency_ms=18.0, gpu_util_pct=70.0, vram_mb=8192.0)
    bp_report = profiler.evaluate_batch(over, budget, baseline_p95_ms=19.0)
    assert bp_report.passed is False
    assert bp_report.admitted_frames == 8
    assert bp_report.rejected_backpressure == 4
    assert any("backpressure" in r for r in bp_report.regressions)


def test_5_dependency_failure_surfaces_telemetry_unavailable_with_cause():
    profiler = VideoWorkloadProfiler()
    budget = WorkloadBudget()

    def failing_probe(_frames):
        raise TimeoutError("nvml-daemon timed out after 500ms")

    with pytest.raises(WorkloadProfileError) as exc:
        profiler.evaluate_batch(_sample_frames(4), budget, telemetry_probe=failing_probe)
    assert exc.value.code == "TELEMETRY_UNAVAILABLE"
    assert isinstance(exc.value.__cause__, TimeoutError)


def test_6_property_and_benchmark_suite_catches_regressions():
    suite = evaluate_video_workload_suite()
    assert suite.total_cases == 12
    assert suite.baseline_passed < suite.total_cases
    assert suite.profiler_passed == suite.total_cases
    assert suite.batched_p95_ms < suite.unbatched_p95_ms
