# Fixed ApexCode smoke fixtures

These source files intentionally contain defects. They are inputs for the
implementation harness, not modules imported by the ordinary pytest suite.
Acceptance files are supervisor-defined and are not editable model outputs.

| Fixture | Editable source | Read-only context | Acceptance |
| --- | --- | --- | --- |
| `parsing` | `parser.py` | none | Seven parsing/error cases |
| `cross_file` | `consumer.py` | `api.py` | Three API compatibility cases |
| `missing_import` | `stats.py` | none | Four numerical/error cases |
| `receipt_window` | `window.py` | none | Seven expiry boundary and validation cases |

Run all cases with `python3 scripts/apex_reliability_eval.py --output scratch/reliability-run-01`. The suite also includes the large-file Telegram help fixture.

Copy one fixture directory to a fresh ignored `scratch/` directory, then invoke
`scripts/apex_work.py` with that copy as `--root`, the listed editable `--file`,
explicit source `--scope` values, a new `--output` path and `--check-profile`
pointing to the copied `checks.json`. Each profile uses the existing local
`apex-code-36gb:latest` image. No image is pulled automatically; a compatible
supervisor-selected image can replace it.

The baseline comparison supplies the same editable files and declared read-only
context directly to `generate_proposal`, then runs the same isolated checks.
Its manual context selection is an advantage the tool workflow must discover.
Record real response token counts, calls, checks, elapsed time and failed runs.
These small fixtures are smoke checks, not a general code-generation benchmark.
