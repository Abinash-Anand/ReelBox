# Pipeline flow and symbols: ReelBox

All paths are planned until their milestone is built. Each stage reads the previous stage's JSON and writes its own into `jobs/<job-id>/`.

## Flow
```text
[raw video]  + config/style.yaml + preset
   |
   v  src/reelbox/stages/ingest.py :: create_job()          (M1)
[jobs/<id>/job.json]          schema: Job
   |
   v  src/reelbox/stages/transcribe.py :: transcribe()      (M2)
[jobs/<id>/audio.wav, transcript.json]   schema: Transcript
   |
   v  src/reelbox/stages/plan.py :: plan_edit()             (M3 rules, M5 LLM hook/story)
[jobs/<id>/edit_plan.json]    schema: EditPlan  (keep ranges, hook, caption chunks, zoom beats)
   |
   v  src/reelbox/stages/frame.py :: plan_framing()         (M3 centre crop, M4 face + safe zones)
[jobs/<id>/framing.json]      schema: Framing
   |
   v  src/reelbox/stages/render.py :: render()              (M3)
[out/<name>_v<n>.mp4 | jobs/<id>/preview.mp4]
```

## Symbols
| Symbol | File | Test |
| :--- | :--- | :--- |
| `Job`, `Transcript`, `EditPlan`, `Framing`, `Style` | `src/reelbox/contracts.py` | `tests/test_contracts.py` |
| `create_job` | `src/reelbox/stages/ingest.py` | `tests/test_ingest.py` |
| `transcribe` | `src/reelbox/stages/transcribe.py` | `tests/test_transcribe.py` |
| `plan_edit` | `src/reelbox/stages/plan.py` | `tests/test_plan.py` |
| `plan_framing` | `src/reelbox/stages/frame.py` | `tests/test_frame.py` |
| `render` | `src/reelbox/stages/render.py` | `tests/test_render.py` |
| `LLMClient` (GWDG, OpenAI-compatible) | `src/reelbox/llm.py` | `tests/test_llm.py` |
| `run_pipeline`, CLI commands | `src/reelbox/cli.py` | `tests/test_cli.py` |

## Isolation rules
- Stages import contracts from `src/reelbox/contracts.py`, never from each other.
- If an intermediate JSON validates against its schema, debug the next stage without opening earlier stages.
- Each stage's test uses fixtures in `tests/fixtures/` and mocks the LLM and Whisper, so it runs without upstream stages or network.
- Only `cli.py` updates `job.json` status; stages return results or raise `StageError` with a plain-language message.
