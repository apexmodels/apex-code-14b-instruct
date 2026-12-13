# Tool investigation validation

Validation date: December 12, 2026. Model: local `apex-coder-14b`.

## Runtime and regression results

- 105 focused offline tests pass; changed Python modules pass Ruff.
- The absolute-path entry point runs from outside the ApexCode repository.
- Real scoped investigation, SQLite resume, generation and receipts were exercised.
- Docker acceptance suites passed seven parsing cases, three cross-file cases,
  and four missing-import cases. The parsing smoke also confirmed UID 65534 and
  that the mounted source could not be written.
- A separate replay seeded a proposal with existing defective source (not claimed
  as model-generated). Its Docker check failed with the actual missing-name error;
  ApexCode received the recorded failure, added the import and passed the revised
  check. That is live functional repair, not a fabricated failure result.
- Proposal generation/checks left source untouched. Apply is a separate reviewed
  operation bound to source hashes.

Docker Desktop was started and the already-installed `apex-code-36gb:latest`
image reused. Its benchmark entry point was explicitly overridden. No image was
pulled. Checks recorded image ID, snapshot hash, profile hash and proposal hash.

## Token and call observations

The following are small smoke samples, not a coding benchmark. Forced investigation
includes planning, tool selection and observed retries/resumes. The selected-file
baseline receives known relevant file paths/context directly and uses the same
local model and acceptance checks.

| Fixture | Investigation calls | Prompt/output tokens | Selected-file calls | Prompt/output tokens | Both checks |
| --- | ---: | ---: | ---: | ---: | --- |
| Parsing | 6 | 4039 / 819 | 1 | 171 / 58 | Passed |
| Cross-file API | 5 | 2982 / 572 | 1 | 194 / 47 | Passed |
| Missing import | 5 | 3063 / 570 | 1 | 176 / 73 | Passed |

These observations motivated `--mode auto`: small explicit-file tasks use direct
ApexCode drafting while broad scopes use investigation. The new automatic direct
parsing run used **one call, 413 prompt tokens and 60 output tokens**, retaining
planning/pinned context and receipts, and passed isolated acceptance checks.
No universal lowest-token or accuracy claim follows from these examples.

## Failures retained during development

Large structured-output module drafts timed out; smaller ApexCode drafts were
reviewed and corrected. Initial live investigation repeated a read and stopped
at the loop guard. Another attempt confused investigation completion with task
completion. Host-controlled tool availability, constrained terminal intents and
a clearer evidence handoff corrected those behaviors. A missing-import finding
was initially mislabeled a blocker; the handoff prompt now distinguishes code
defects from unavailable requirements. Failed runs remain in local evidence.

Initial check attempts correctly blocked while Docker was unavailable. After
starting the installed service, actual container checks passed. Offline cases
also cover missing isolation, output/time limits, stale source/evidence, identity
mismatch, immutable check inputs including hard-link aliases, receipt capture,
checkpoint concurrency and absent check evidence.

## Reproduction and evidence

Fixed source/acceptance fixtures live in `tests/fixtures/apex_work/`. Copy them
to a fresh ignored scratch directory before invoking the harness; source defects
are intentional. Run the command documented in `automatic_apex_workflow.md` with
explicit scopes and the copied check profile. Use `--mode investigate` when
reproducing the investigation side of the comparison.

Local artifacts are retained in:

- `scratch/automatic-work-smoke/`: initial failures, automatic/direct receipts,
  parsing proposals and actual container logs.
- `scratch/tool-evaluation/cross_file/` and `missing_import/`: proposals,
  model-call metadata, checks and selected-context baselines.
- `scratch/tool-evaluation/live-repair/`: failed seed check, actual repair receipt
  and successful revised check.
- `scratch/tool-evaluation/summary.json`: observed comparison counters.

These receipts are trusted local audit records, not cryptographic attestations.
Only received model responses provide token counters. Workspace instructions
establish the default for Codex; they do not intercept arbitrary host tools or
replace Codex's underlying model. Explicit user overrides remain supported.
