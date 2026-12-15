<!-- Max 60 lines. Use symbol names, never line numbers. Delete this line. -->
# Pipeline flow and symbols: <project name>

## Flow
```text
[<input>]
   |
   v  <path/stage_1> :: <function>()
[<intermediate artifact path>]   schema: <SchemaName>
   |
   v  <path/stage_2> :: <function>()
[<output path>]
```

## Symbols
| Symbol | File | Test |
| :--- | :--- | :--- |
| `<SchemaName>` | `<schemas file>` | `<test file>` |
| `<function>` | `<path>` | `<test file>` |

## Isolation rules
- Stages import contracts from `<schemas file>`, never from each other.
- If an intermediate artifact validates against its schema, debug the next stage without opening earlier stages.
- Each stage's test uses fixtures and mocks external calls, so it runs without upstream stages or network.
