<!-- Max 50 lines. Write rules, not descriptions. Delete this line. -->
# Architecture: <project name>

## Layers
| Layer | Folder | Owns | Must never |
| :--- | :--- | :--- | :--- |
| Frontend | `<path>` | Display, user input, client-side validation for convenience only | Compute business results (prices, scores, predictions, permissions), call the database, duplicate a backend rule |
| API / controllers | `<path>` | HTTP, request validation, mapping to and from contract types | Hold business rules, query the database directly |
| Services | `<path>` | Business rules and workflows | Know about HTTP or UI |
| Data access | `<path>` | Queries and persistence | Hold business rules |

## Dependency direction
Frontend -> API -> Services -> Data access. Never the reverse. The frontend reaches the backend only through the API.

## Where business rules live
In services only. If the frontend needs a computed value, the API returns it.

## Contracts
- Source of truth: `<contracts/openapi.yaml or shared types path>`
- <How types are generated for each side, e.g. `npm run gen:api`>
- Change the contract first, then both sides.

## Examples from this project
- <Rule X (e.g. "is this train late?") -> service `<name>`; the frontend only shows the flag the API returns.>

## Mechanical checks
- <Import rule that fails the build, e.g. dependency-cruiser or ESLint `no-restricted-imports`: frontend can't import backend code; controllers can't import repositories.>
- <Business-rule tests live in the backend test suite.>
