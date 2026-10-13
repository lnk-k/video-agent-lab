from video_agent.segments import build_chunks, quality_report


def seg(i, start, end):
    return {"id": str(i), "start_ms": start, "end_ms": end, "text": f"原文{i}"}


def test_no_group_across_uncovered_interval():
    source = [seg(0, 0, 7200), seg(1, 7200, 18000), seg(2, 45000, 51000)]
    chunks = build_chunks(source)
    assert [c["segment_ids"] for c in chunks] == [["0", "1"], ["2"]]
    assert chunks[0]["end_ms"] == 18000
    assert chunks[1]["start_ms"] == 45000
    assert build_chunks(source) == chunks
    assert build_chunks([seg(4, 0, 7200), *source[1:]])[0]["id"] != chunks[0]["id"]


def test_oversized_asr_interval_is_flagged_not_fabricated():
    source = [seg(0, 0, 45000)]
    chunks = build_chunks(source)
    assert len(chunks) == 1 and chunks[0]["oversized"]
    assert chunks[0]["segment_ids"] == ["0"]


def test_quality_includes_leading_internal_and_trailing_gaps():
    report = quality_report([seg(0, 6000, 10000), seg(1, 20000, 25000)], 32000)
    assert report["covered_ms"] == 9000
    assert [g["duration_ms"] for g in report["uncovered_intervals"]] == [6000, 10000, 7000]
    assert report["needs_review"]
    assert quality_report([], 10000)["coverage_ratio"] == 0


def test_grouping_preserves_all_source_ids_and_maximum():
    source = [seg(i, i*8000, (i+1)*8000) for i in range(10)]
    chunks = build_chunks(source, target_ms=15000, max_ms=20000)
    assert [sid for c in chunks for sid in c["segment_ids"]] == [s["id"] for s in source]
    assert all(c["end_ms"]-c["start_ms"] <= 20000 for c in chunks)
