# Commands, verified quirks and tuning log

Add an entry only after it has been run and seen to work. Format: `[area] symptom -> cause -> fix`. Compact this file when it passes 80 lines.

## Capped commands
- Test one file: `pytest -q --tb=short <file>`
- Test all: `pytest -q --tb=short 2>&1 | tail -20`
- ffmpeg: add `-hide_banner -loglevel error`; for long runs append `2>&1 | tail -20`
- Work in progress: `git status --short`

## Verified quirks and fixes
- (none yet)

## Tuning log
| Date | Parameter | From -> to | Score (train / held-out) | Kept? |
| :--- | :--- | :--- | :--- | :--- |
