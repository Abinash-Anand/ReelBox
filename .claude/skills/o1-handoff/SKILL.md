---
name: o1-handoff
description: Close a milestone. Run the tests, update HANDOFF.md, commit, and say whether to /clear.
disable-model-invocation: true
---

# Close the milestone

1. Run the project's full test command with capped output. If anything fails, report the failure and stop. Don't commit.
2. Rewrite `.claude/docs/HANDOFF.md`, keeping its sections and staying under 40 lines:
   - **Current focus:** the next module or feature.
   - **Completed and verified:** add what just passed.
   - **Next step:** one concrete action, naming the file and the test command.
   - **Open questions:** anything waiting on the user.
3. If this session fixed a non-obvious problem that isn't in `.claude/docs/MEMO.md`, add one line: `[area] symptom -> cause -> fix`.
4. If a doc in `docs/features/` is now done, set its status to `implemented (code and tests are the source of truth)`.
5. Run `git status --short`. If it shows files that shouldn't be committed (secrets, large media, build output), stop and ask. Otherwise commit everything with a short message such as `feat: delay endpoint` or `fix: resample audio to 16 kHz`.
6. Tell the user, in two lines, what was committed and whether to run `/clear` now. Say yes if the next step uses different files or context is above about 40%; otherwise say no.
