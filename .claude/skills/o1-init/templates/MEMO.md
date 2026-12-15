# Commands, verified quirks and tuning log

Add an entry only after it has been run and seen to work. Format: `[area] symptom -> cause -> fix`. Compact this file when it passes 80 lines.

## Capped commands
- Test one file: `<command>`
- Test all: `<command> 2>&1 | tail -20`
- Long command output: append `2>&1 | tail -20`
- Work in progress: `git status --short`

## Verified quirks and fixes
- (none yet)

## Tuning log
| Date | Parameter | From -> to | Score (train / held-out) | Kept? |
| :--- | :--- | :--- | :--- | :--- |
