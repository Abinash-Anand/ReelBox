<!-- Max 60 lines. Delete this line. -->
# Feature: <name>

Status: draft
Spec link: `docs/SPEC.md`, acceptance item <n>

## Goal
<One or two sentences: what the user can do after this feature that they can't do now.>

## Behavior
- <What the user does, what they see. Include the empty, loading and error states.>

## Contract changes
- <Endpoint, schema or type, by name, with the change. Example: `GET /delays?line=S1` returns `DelayForecast[]`. Point to the contract file; don't copy it.>

## Work per layer
| Layer | Files | Responsibility in this feature |
| :--- | :--- | :--- |
| Contract | <path> | <what changes> |
| Backend | <paths> | <business rules, validation, data access> |
| Frontend | <paths> | <display and input only> |

## Edge cases
- <Invalid input, missing data, timeouts, empty results.>

## Acceptance checks (each one is a test)
1. <Check> -> `<test file or test name>`
2. <Check> -> `<test file or test name>`

## Out of scope
- <What this feature deliberately does not do.>
