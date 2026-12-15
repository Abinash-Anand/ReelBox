---
name: o1-feature
description: Write a short design doc for one feature in docs/features/, get it approved, then build the feature layer by layer with a test for each step.
disable-model-invocation: true
argument-hint: "[feature-name]"
---

# Design, then build: $ARGUMENTS

1. Read `docs/SPEC.md`, `docs/ARCHITECTURE.md` (if it exists) and the contract file named in the project `CLAUDE.md`. Read nothing else yet.
2. Use a short kebab-case file name for the feature, such as `docs/features/delay-alerts.md`.
   - If that file exists with status `implemented`, tell the user and stop.
   - If it exists as a draft, continue from it.
3. Otherwise write it from `${CLAUDE_SKILL_DIR}/templates/feature.md`, in at most 60 lines. Refer to contract entries by name; don't copy them.
4. Show the doc to the user and wait for approval or changes. Write no code before approval.
5. Build in this order, committing after each step that passes its test:
   1. Contract change (schemas, shared types or `openapi.yaml`), with generated types updated if the project generates them.
   2. Backend, or the upstream stage, with its test.
   3. Frontend, or the downstream stage, with its test.
   Each step: write, run the narrow test, fix, commit. Keep business rules in the layer `docs/ARCHITECTURE.md` names.
6. When every acceptance check in the doc passes:
   - Set the doc's status line to `implemented (code and tests are the source of truth)`.
   - Then follow the `/o1-handoff` steps.
