from stampscribe.merge import merge_chunk_results


def chunk(index, offset, duration, segments, language="en"):
    return {
        "index": index,
        "offset": offset,
        "duration": duration,
        "language": language,
        "language_probability": 0.9,
        "segments": segments,
    }


class TestMergeChunkResults:
    def test_empty_input_yields_empty_transcript(self):
        result = merge_chunk_results([])
        assert result == {"language": None, "duration": 0.0, "text": "", "segments": []}

    def test_offsets_shift_segment_timestamps_to_absolute(self):
        result = merge_chunk_results(
            [
                chunk(0, 0.0, 300.0, [{"start": 0.0, "end": 4.5, "text": " Hello world."}]),
                chunk(1, 300.0, 100.0, [{"start": 1.2, "end": 5.0, "text": " Second chunk."}]),
            ]
        )
        assert result["segments"][0]["start"] == 0.0
        assert result["segments"][0]["end"] == 4.5
        assert result["segments"][1]["start"] == 301.2
        assert result["segments"][1]["end"] == 305.0

    def test_segments_renumbered_sequentially_across_chunks(self):
        result = merge_chunk_results(
            [
                chunk(
                    0,
                    0.0,
                    10.0,
                    [
                        {"start": 0.0, "end": 1.0, "text": "a"},
                        {"start": 1.0, "end": 2.0, "text": "b"},
                    ],
                ),
                chunk(1, 10.0, 10.0, [{"start": 0.0, "end": 1.0, "text": "c"}]),
            ]
        )
        assert [s["id"] for s in result["segments"]] == [0, 1, 2]

    def test_chunks_merged_in_index_order_regardless_of_input_order(self):
        result = merge_chunk_results(
            [
                chunk(1, 10.0, 10.0, [{"start": 0.0, "end": 1.0, "text": "second"}]),
                chunk(0, 0.0, 10.0, [{"start": 0.0, "end": 1.0, "text": "first"}]),
            ]
        )
        assert result["text"] == "first second"

    def test_full_text_joins_trimmed_segments(self):
        result = merge_chunk_results(
            [
                chunk(
                    0,
                    0.0,
                    10.0,
                    [
                        {"start": 0.0, "end": 1.0, "text": "  Hello. "},
                        {"start": 1.0, "end": 2.0, "text": ""},
                        {"start": 2.0, "end": 3.0, "text": " Bye."},
                    ],
                ),
            ]
        )
        assert result["text"] == "Hello. Bye."

    def test_language_is_duration_weighted_majority(self):
        result = merge_chunk_results(
            [
                chunk(0, 0.0, 500.0, [], language="de"),
                chunk(1, 500.0, 100.0, [], language="en"),
                chunk(2, 600.0, 100.0, [], language="en"),
            ]
        )
        assert result["language"] == "de"  # 500s of German beats 200s of English

    def test_total_duration_from_last_chunk(self):
        result = merge_chunk_results(
            [
                chunk(0, 0.0, 300.0, []),
                chunk(1, 300.0, 127.5, []),
            ]
        )
        assert result["duration"] == 427.5

    def test_silent_audio_produces_no_language(self):
        result = merge_chunk_results([chunk(0, 0.0, 10.0, [], language=None)])
        assert result["language"] is None
