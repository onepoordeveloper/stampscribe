#!/usr/bin/env bash
# Generates sample audio files for testing the transcription service.
# Requires ffmpeg built with the flite TTS filter (Debian/Ubuntu ffmpeg has it).
#
# Usage: ./samples/generate.sh [output-dir]   (default: samples/)
set -euo pipefail

OUT="${1:-$(dirname "$0")}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# grep must drain the stream (no -q): with pipefail, an early grep exit would
# SIGPIPE ffmpeg and falsely fail the check.
if ! ffmpeg -hide_banner -filters 2>/dev/null | grep flite >/dev/null; then
    echo "error: this ffmpeg build lacks the flite TTS filter" >&2
    exit 1
fi

ff() { ffmpeg -hide_banner -loglevel error -y "$@"; }

SHORT_TEXT="The quick brown fox jumps over the lazy dog. \
This recording tests the transcription service with a short sample of clear English speech."

LONG_TEXT="This is a long form narration used to exercise the chunking pipeline. \
The transcription service splits recordings at natural pauses into chunks of roughly five minutes, \
transcribes every chunk in parallel on separate workers, and merges the results back together \
with adjusted timestamps. If you are reading this transcript, the merge logic preserved the \
original order of the audio. Each repetition of this paragraph is followed by a pause, \
giving the silence detector a natural place to cut."

echo "$SHORT_TEXT" > "$TMP/short.txt"
echo "$LONG_TEXT"  > "$TMP/long.txt"

# --- base speech (~12s), reused for every format ---
ff -f lavfi -i "flite=textfile=$TMP/short.txt:voice=slt" -ar 16000 "$TMP/speech.wav"

echo "==> format coverage"
ff -i "$TMP/speech.wav" -c:a pcm_s16le            "$OUT/speech.wav"
ff -i "$TMP/speech.wav" -c:a libmp3lame -q:a 4    "$OUT/speech.mp3"
ff -i "$TMP/speech.wav" -c:a aac -b:a 96k         "$OUT/speech.m4a"
ff -i "$TMP/speech.wav" -c:a flac                 "$OUT/speech.flac"
ff -i "$TMP/speech.wav" -c:a libvorbis -q:a 4     "$OUT/speech.ogg"
ff -i "$TMP/speech.wav" -c:a libopus -b:a 64k     "$OUT/speech.opus"
ff -i "$TMP/speech.wav" -c:a libopus -b:a 64k     "$OUT/speech.webm"
ff -i "$TMP/speech.wav" -c:a aac -b:a 96k -f adts "$OUT/speech.aac"

echo "==> video container (audio must be extracted, video discarded)"
ff -f lavfi -i "testsrc=duration=12:size=320x240:rate=10" -i "$TMP/speech.wav" \
   -shortest -c:v mpeg4 -c:a aac "$OUT/video-with-speech.mp4"

echo "==> edge cases"
# stereo 44.1kHz input — exercises downmix + resample to 16kHz mono
ff -i "$TMP/speech.wav" -ac 2 -ar 44100 -c:a libmp3lame "$OUT/speech-stereo-44k.mp3"
# speech buried in tone noise — transcription quality test
ff -i "$TMP/speech.wav" -f lavfi -i "sine=frequency=340:duration=12" \
   -filter_complex "[1]volume=0.08[n];[0][n]amix=inputs=2:duration=first" \
   -c:a libmp3lame "$OUT/speech-noisy.mp3"
# pure silence — must complete with an empty transcript, not fail
ff -f lavfi -i "anullsrc=r=16000:cl=mono:d=30" -c:a libmp3lame "$OUT/silence-30s.mp3"
# music-like tone, no speech — VAD should yield an empty transcript
ff -f lavfi -i "sine=frequency=440:duration=15" -c:a libmp3lame "$OUT/tone-no-speech.mp3"
# sub-second clip — shortest valid input
ff -f lavfi -i "flite=text='Hi.':voice=slt" -t 1 "$OUT/tiny-1s.wav"
# not audio at all — must fail the job with a clear error, not hang or retry forever
head -c 4096 /dev/urandom > "$OUT/corrupt.mp3"
# wrong extension — API must reject with 415 before any processing
echo "plain text, not audio" > "$OUT/unsupported.txt"

echo "==> long narration (~12 min) — triggers multi-chunk fan-out"
ff -f lavfi -i "flite=textfile=$TMP/long.txt:voice=slt" -ar 16000 "$TMP/block.wav"
ff -f lavfi -i "anullsrc=r=16000:cl=mono:d=2" "$TMP/gap.wav"
ff -i "$TMP/block.wav" -i "$TMP/gap.wav" -filter_complex "[0][1]concat=n=2:v=0:a=1" "$TMP/unit.wav"
UNIT_S=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$TMP/unit.wav")
LOOPS=$(python3 -c "print(max(0, round(720 / $UNIT_S) - 1))")
ff -stream_loop "$LOOPS" -i "$TMP/unit.wav" -c:a libmp3lame -q:a 4 "$OUT/long-speech-12min.mp3"

echo
ls -lh "$OUT" | grep -v generate.sh
