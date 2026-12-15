# Commands, verified quirks and tuning log

Add an entry only after it has been run and seen to work. Format: `[area] symptom -> cause -> fix`. Compact this file when it passes 80 lines.

## Capped commands
- Test one file: `pytest -q --tb=short <file>`
- Test all: `pytest -q --tb=short 2>&1 | tail -20`
- ffmpeg: add `-hide_banner -loglevel error`; for long runs append `2>&1 | tail -20`
- Work in progress: `git status --short`

## Verified quirks and fixes
- [whisper] `transcribe(path)` fails with `open() got an unexpected keyword argument 'metadata_errors'` -> newest PyAV broke faster-whisper's file decoding -> decode with ffmpeg to 16 kHz mono s16 wav and pass a float32 numpy array.
- [network] Whisper model download fails with 403 on `us.aws.cdn.hf.co` -> Hugging Face redirects model files to that CDN -> host is allowed in the `reelbox` cloud environment (with huggingface.co and the xethub hosts).
- [fixtures] Speech test clips: `espeak-ng -v en|de -s 150 -w out.wav "text"` (installed by the environment's setup script).

## Tuning log
| Date | Parameter | From -> to | Score (train / held-out) | Kept? |
| :--- | :--- | :--- | :--- | :--- |
