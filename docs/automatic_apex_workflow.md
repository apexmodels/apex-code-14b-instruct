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

The model cannot edit the profile or declared acceptance files. A fresh snapshot
contains current scoped files, acceptance dependencies, and the proposed edits;
the host working tree stays unchanged. Checks use an existing Docker image pinned
to its ID, no network, a read-only mount/root filesystem, a non-root user, dropped
capabilities, resource limits, timeouts and bounded output. The runtime never pulls
images automatically and never falls back to host execution. Missing Docker or
image prerequisites returns `blocked`.

Real check failures can drive at most two model repair passes (`--max-repairs`,
0-3). Failure excerpts, immutable original constraints and candidate code are fed
back to ApexCode. Each revised proposal receives its own receipt and checks.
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

The implementation passes 105 focused offline tests and lint checks. Real
Docker acceptance suites passed for parsing, a cross-file API mismatch and a
missing import. A replay of existing defective source produced a real failing
check; ApexCode then repaired it and the revised Docker check passed. The default
auto fast path passed the parsing suite with one recorded model call.

See [validation results and cost tradeoffs](tool_investigation_validation.md).
Docker Desktop was started for live validation; the existing local ApexCode image
was reused. No image was downloaded. Results are smoke evidence, not a general
benchmark or a claim that all future coding tasks will succeed.
