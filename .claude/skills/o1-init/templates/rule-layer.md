---
paths:
  - "<layer folder>/**"
---

# <Layer name> rules (from docs/ARCHITECTURE.md)

- This layer owns: <copy the "Owns" cell>
- Never in this layer: <copy the "Must never" cell>
- Talks only to: <next layer in the dependency direction>
- If you need a business rule here, stop. Put it in the services layer and expose the result through the contract.
