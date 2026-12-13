# Automatic ApexCode implementation workflow

## Default routing

Workspace `AGENTS.md` now tells Codex to use ApexCode automatically for code
changes, including fixes, refactors and tests. Read target-repository instructions
first. An explicit user override wins. This is durable instruction routing, not
host-model replacement or an interceptor for arbitrary Codex tool calls.

Use the same entry point from any working directory:

```bash
python3 /Users/nileshchakraborty/workspace/apex-code-36gb/scripts/apex_work.py \
  --root /absolute/project --task "Concrete implementation request" \
  --file src/parser.py --scope src --scope tests \
  --important "Preserve the public API" \
  --output /absolute/project/scratch/parser-proposal.json
```

Codex supplies the task and scope without asking the user to repeat the ApexCode
preference. ApexCode drafts code; Codex reviews it and chooses verification.
The command initializes a persistent planning session and requests a source-safe
proposal. `--mode auto` is the default: at most two explicitly selected editable
files with no directory scopes use a one-call direct drafting path. Broader scopes
use model-driven investigation. `--mode investigate` forces tools; `--mode direct`
uses only selected files and declared references. Both routes retain pinned context,
source evidence and actual model-call receipts. It does not apply source changes.
Model failure returns a blocker; there is no silent Codex/model fallback.

## Scoped tools and retained context

The investigator can request literal `search_code`, ranged `read_file`, Python
`inspect_symbols`, `finish`, or `blocked`. Host code validates every JSON request,
limits paths/results/calls, and changes available tools as evidence accumulates.
`finish` means evidence handoff to generation, not implementation verification.
There is no arbitrary shell tool. Symbols are parsed without importing code.

Scopes are explicit files/directories. Editable files and references join the
manifest automatically. Hidden/cache directories, symlinks and common binaries
are skipped during directory walks; explicit protected paths are rejected.
Reads are capped at 256 KiB per file and 8 MiB per action. Search returns at most
50 matches; reads return at most 200 lines. Long line/signature excerpts and
observations have explicit truncation metadata. Only previews enter model
context; complete tool results remain in SQLite.

State defaults to `<root>/scratch/apex-work.sqlite`. Its path and selected mode
are included in the result. Inspect a session with the lower-level command:

```bash
python3 -m scripts.apex_implement context --root /absolute/project \
  --state /absolute/project/scratch/apex-work.sqlite --session SESSION_ID
```

 Auto session IDs include the
task/policy and editable-file baseline, so changed source gets a fresh default
session. `--session NAME` explicitly resumes a particular checkpoint. Finished
reads are not repeated after resume; pending reads are safe to retry. Changed
source/evidence or planning revisions block stale proposals. Pinned requirements
survive summaries. The default call budget is 16 (`--max-steps`, maximum 32), with
a 15-minute model-work deadline and existing bounded generation retries.

## Targeted edits in large Python files

Add `--edit-symbol path.py:Qualified.name` alongside the matching `--file`.
For example:

```bash
python3 scripts/apex_work.py --root /absolute/project --mode direct \
  --task "Fix the permissions checked by Bot.help_reply" \
  --file src/bot.py --edit-symbol src/bot.py:Bot.help_reply \
  --output /absolute/project/scratch/help-proposal.json
```

Each selected file can target one existing named function, async function,
or class, including nested definitions. The generation prompt includes the
selected definition and its decorators. Use `--context` for small related
references such as API contracts. Investigation mode can also read explicitly
scoped source through its usual tools.

ApexCode returns a definition with its original kind, name and indentation.
The harness reconstructs and compiles the whole file locally. Proposal output
still contains complete files and uses the original file hashes for stale-source
checks. Use whole-file mode when the change needs imports or multiple sibling
definitions. Prompt, artifact and Docker snapshot limits still apply.

## Receipts

For `proposal.json`, `proposal.json.receipt.json` records actual model response
metadata, request hashes, evidence references and the proposal's file hash.
Counters unavailable from the server remain null. Received failed responses are retained;
transport failures without responses cannot supply token counters. Their blockers remain in checkpoints;
model-call metadata excludes full prompts and source content. The surrounding
receipt includes the original task ask and artifact references. These are trusted local audit
artifacts, not signed attestations. A success receipt requires a recorded model
generation call. Reuse of an existing output path is rejected.

## Optional isolated checks and functional repair

Pass `--check-profile /absolute/project/checks.json` to capture a supervisor-defined
profile before any generation. Example:

```json
{
  "version": 1,
  "image": "python:3.13-slim",
  "files": ["tests/acceptance.py"],
  "checks": {
    "acceptance": {
      "argv": ["python", "tests/acceptance.py"],
      "cwd": ".",
      "timeout": 30
    }
  }
}
```

The model cannot edit the profile or declared acceptance files. For behavior such
as command inventories and permission boundaries, write the expected behavior
in independent checks, including rejected inputs. Pin the same requirements
with `--important` so they survive planning summaries. A fresh snapshot
contains current scoped files, acceptance dependencies, and the proposed edits;
the host working tree stays unchanged. Checks use an existing Docker image pinned
to its ID, no network, a read-only mount/root filesystem, a non-root user, dropped
capabilities, resource limits, timeouts and bounded output. The runtime never pulls
images automatically and never falls back to host execution. Missing Docker or
image prerequisites returns `blocked`.

Real check failures can drive at most two model repair passes (`--max-repairs`,
0-3). Repairs send a JSON request with `intent: repair`, the original ask,
pinned requirements, bounded check output and the candidate source. Where a
failed candidate changed a file, the model sees that candidate in the editable
context. Targeted repairs send only the edited definition from that file. The
host still bases the reconstructed proposal on the original file snapshot. A repeated failed edit is recorded in a repair receipt and
stops the loop before another check run. Invalid Python receives bounded syntax
feedback, and a repeated invalid draft also stops early.
Artifacts use new names; the model cannot claim a check passed. Test output is
untrusted data. The end status is `ready_to_apply` only after all required checks
actually pass for that candidate; otherwise it is `failed` or `blocked`.

Review the final diff and apply the exact proposal explicitly:

```bash
python3 -m scripts.apex_implement apply --root /absolute/project \
  --proposal /absolute/project/scratch/parser-proposal.json
```

Use the final repaired proposal path when repair occurred. Existing source hashes
are checked again during apply. Check reports and bounded logs live beside each
proposal. Docker checks require a compatible local image with the needed test
dependencies installed in advance.

## Regression checks

```bash
python3 -m pytest tests/test_agent_cards.py tests/test_apex_context.py \
  tests/test_apex_implement.py tests/test_apex_tools.py tests/test_apex_work.py \
  tests/test_apex_model_audit.py tests/test_apex_checks.py -q
```

Coverage includes strict JSON rejection, scope escapes, symlink replacement,
stale evidence, bounded output/time, model identity, restart behavior, actual
invocation capture, snapshot isolation policy and check-driven repair. Live
smoke artifacts are in ignored `scratch/automatic-work-smoke/`; failed runs are
retained alongside successful proposals rather than presented as successes.


## Current validation

The implementation passes 117 focused offline tests. Real
Docker acceptance suites passed for parsing, a cross-file API mismatch and a
missing import. A replay of existing defective source produced a real failing
check; ApexCode then repaired it and the revised Docker check passed. The default
auto fast path passed the parsing suite with one recorded model call.

The Telegram regression fixture is in `tests/fixtures/telegram_symbol/`. Copy it
to a fresh scratch directory and prepend comment lines to `bot.py` to exceed
48 KB. Run the targeted edit example with `--file bot.py`,
`--edit-symbol bot.py:Bot.help_reply`, and the fixture's `--check-profile`.
The baseline deliberately exposes admin help too broadly.

In a live run on a 63,297-byte fixture, Docker rejected an incorrect permission
check. ApexCode repeated the failed edit and the harness stopped after the
duplicate without testing it again. A second attempt still accepted boolean IDs
and was blocked. With an explicitly reviewed method supplied as context, the
model produced a proposal that passed the exact command inventory and all 13
permission cases in one call (780 input tokens, 198 output tokens).

See [validation results and cost tradeoffs](tool_investigation_validation.md).
Docker Desktop was started for live validation; the existing local ApexCode image
was reused. No image was downloaded. Results are smoke evidence, not a general
benchmark or a claim that all future coding tasks will succeed.

## Reliability evaluation and promotion gate

Run the fixed evaluation with a fresh output directory and the existing local
`apex-code-36gb:latest` Docker image:

```bash
python3 scripts/apex_reliability_eval.py --output scratch/reliability-run-01
```

Use `--model` and a different output directory to compare an explicitly
selected local model. Use `--case telegram_help` to reproduce only the
permission case. For a fair comparison, keep the fixture hashes, tasks,
local check image, and `--max-repairs` identical.

Each case runs through the canonical ApexCode CLI in a separate copy of the
fixture. Acceptance files stay outside the prompt and cannot be edited by the
model. The evaluator verifies that inputs did not change, records the original
and final acceptance statuses, and writes per-case model calls, token counts,
and observed check outcomes. The run exits nonzero when any case fails or is
blocked. It does not apply proposals.

The December 12 local run of `apex-coder-14b` passed four of five cases in six
model calls. Parsing, cross-file API compatibility, a missing import, and
receipt expiry each passed on the first draft. The Telegram permission fixture
failed on the first draft and after one repair. The repair still accepted
inputs that should receive ordinary help. The evaluator exited nonzero and
the failed proposals were never applied. These fixtures are reproducible smoke
tests for separate tasks rather than a measurement of general model quality.

The explicit repair request also repaired an omitted 60-second retry cap in a
separate positive control. On two earlier rejected Telegram candidates, the
model repeated its failing output. Regenerating from the original and sampling
at a different temperature passed neither case. Keep deterministic decoding,
the duplicate guard, and independently verified acceptance as the default.

Before promoting new model weights or decoding settings, run the fixed suite
and add cases from repositories that were not used for tuning. Compare
first-pass acceptance, repair acceptance, duplicate drafts, and model-call
cost. For failed permission cases, inspect the check log and submit a reviewed
excerpt as explicit context for a new proposal, then repeat the same
acceptance checks.
