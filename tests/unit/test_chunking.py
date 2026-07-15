from stampscribe.audio.chunking import parse_silences, plan_chunks

SAMPLE_STDERR = """
[silencedetect @ 0x5566] silence_start: 299.5
[silencedetect @ 0x5566] silence_end: 300.5 | silence_duration: 1.0
[silencedetect @ 0x5566] silence_start: 610.25
[silencedetect @ 0x5566] silence_end: 611.75 | silence_duration: 1.5
size=N/A time=00:20:00.00 bitrate=N/A speed= 500x
"""


class TestParseSilences:
    def test_extracts_midpoints_of_silence_windows(self):
        assert parse_silences(SAMPLE_STDERR) == [300.0, 611.0]

    def test_returns_empty_for_output_without_silences(self):
        assert parse_silences("size=N/A time=00:01:00.00") == []

    def test_tolerates_trailing_start_without_end(self):
        stderr = SAMPLE_STDERR + "[silencedetect @ 0x5566] silence_start: 900.0\n"
        assert parse_silences(stderr) == [300.0, 611.0]


class TestPlanChunks:
    def test_short_file_is_a_single_chunk(self):
        chunks = plan_chunks(120.0, [60.0])
        assert len(chunks) == 1
        assert (chunks[0].start, chunks[0].end) == (0.0, 120.0)

    def test_zero_or_negative_duration_yields_no_chunks(self):
        assert plan_chunks(0.0, []) == []
        assert plan_chunks(-5.0, []) == []

    def test_cuts_at_silence_nearest_target(self):
        chunks = plan_chunks(1000.0, [290.0, 610.0, 895.0], target=300, max_len=600, min_len=30)
        assert [(c.start, c.end) for c in chunks] == [(0.0, 290.0), (290.0, 610.0), (610.0, 1000.0)]

    def test_hard_cut_when_no_silence_available(self):
        chunks = plan_chunks(1500.0, [], target=300, max_len=600, min_len=30)
        assert [(c.start, c.end) for c in chunks] == [
            (0.0, 600.0),
            (600.0, 1200.0),
            (1200.0, 1500.0),
        ]

    def test_silences_too_close_to_cursor_are_ignored(self):
        # Only silence is at 10s — inside min_len, so the planner must hard-cut instead
        # of producing a degenerate 10-second chunk.
        chunks = plan_chunks(700.0, [10.0], target=300, max_len=600, min_len=30)
        assert [(c.start, c.end) for c in chunks] == [(0.0, 600.0), (600.0, 700.0)]

    def test_chunks_are_contiguous_and_cover_the_file(self):
        duration = 7200.0  # the 2-hour max
        silences = [float(s) for s in range(250, 7200, 250)]
        chunks = plan_chunks(duration, silences)

        assert chunks[0].start == 0.0
        assert chunks[-1].end == duration
        for prev, cur in zip(chunks, chunks[1:], strict=False):
            assert prev.end == cur.start
        assert all(c.duration <= 600.0 for c in chunks)
        assert [c.index for c in chunks] == list(range(len(chunks)))

    def test_silence_points_outside_file_are_ignored(self):
        chunks = plan_chunks(700.0, [-5.0, 9000.0], target=300, max_len=600, min_len=30)
        assert [(c.start, c.end) for c in chunks] == [(0.0, 600.0), (600.0, 700.0)]
