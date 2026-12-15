---
name: o1-init
description: Set up O1-Kit in the current project (project CLAUDE.md, spec, architecture or pipeline map, handoff, memo, settings). Run once per project.
disable-model-invocation: true
argument-hint: "[one-line project goal]"
---

# Set up O1-Kit in this project

Goal from the user (may be empty): $ARGUMENTS

Templates are in `${CLAUDE_SKILL_DIR}/templates/`. Read a template only when you are about to write its file.

## 1. Look before asking (read-only, keep it short)
- Run `git status` and list the top level of the project, one level deep.
- Read only the manifests that exist: `package.json`, `pyproject.toml`, `requirements*.txt`, `angular.json`, `nest-cli.json`, `go.mod`, `Cargo.toml`, `docker-compose.yml`. Don't read source files.
- Note the languages, frameworks, test runner and test command, main folders, and build or output folders.
- If any O1 file already exists (`CLAUDE.md`, `docs/SPEC.md`, `.claude/docs/HANDOFF.md`), list them and ask whether to update or skip each one. Never overwrite a file without asking.

## 2. Ask the user, in one message, at most four questions
1. The goal in one or two sentences (skip if given above).
2. What is in scope for the first version, and what is out of scope.
3. The project kind. Suggest one from what you saw: **pipeline** (stages run in order), **full-stack** (frontend plus backend), **library**, or **CLI/tool**.
4. The test command, only if you couldn't find one.

Wait for the answers before writing anything.

## 3. Write the files for that kind

| File | Template | Pipeline | Full-stack | Library | CLI |
| :--- | :--- | :---: | :---: | :---: | :---: |
| `CLAUDE.md` | `CLAUDE.md` | ✓ | ✓ | ✓ | ✓ |
| `docs/SPEC.md` | `SPEC.md` | ✓ | ✓ | ✓ | ✓ |
| `.claude/docs/HANDOFF.md` | `HANDOFF.md` | ✓ | ✓ | ✓ | ✓ |
| `.claude/docs/MEMO.md` | `MEMO.md` | ✓ | ✓ | ✓ | ✓ |
| `.claude/settings.json` | `settings.json` | ✓ | ✓ | ✓ | ✓ |
| `docs/DAG.md` | `DAG.md` | ✓ | | | |
| `docs/ARCHITECTURE.md` | `ARCHITECTURE.md` | | ✓ | | |
| `.claude/rules/<layer>.md`, one per layer | `rule-layer.md` | | ✓ | | |
| `docs/features/.gitkeep` | none | | ✓ | | |

While writing:
- Fill every placeholder with this project's real paths and commands. If a path doesn't exist yet, write the planned path and add `(planned)`. Leave no `<...>` placeholders, and delete table rows that don't apply.
- Stay within the line limit stated at the top of each template, then delete that comment line.
- The project `CLAUDE.md` holds only project facts: commands, the path table and project-specific rules. The general working rules already load from `~/.claude/rules/o1-kit.md`, so don't repeat them.
- Name one contract location (for example `contracts/openapi.yaml`, a shared types package, or `schemas.py`) and put it in the path table. Create the file only if the user agrees.
- `.claude/settings.json`: allow the test command (for example `Bash(npm test *)` or `Bash(pytest *)`), `Bash(git add *)` and `Bash(git commit *)`. Deny reading this project's build or output folders with `/`-anchored paths, such as `Read(/dist/**)`. If the file already exists, merge into it; don't replace it.
- `.gitignore`: add any missing entries for dependency and output folders.
- Full-stack only: write one path-scoped rule per layer in `.claude/rules/`, with `paths:` set to that layer's folder, taking the "owns" and "never" lines from `docs/ARCHITECTURE.md`.

## 4. Finish
1. Show the user the list of files written and a five-line summary of `docs/SPEC.md`. Ask for corrections and apply them.
2. After the user approves: run `git init` if needed, then commit with the message `chore: add O1-Kit files`.
3. Set the next step in `HANDOFF.md` to the first module or feature.
4. Tell the user what to do next: `/o1-feature <name>` for a full-stack project, or "start the first module" otherwise.
