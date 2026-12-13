# ApexCode tool-driven investigation plan

Status: implemented and validated. Automatic workspace routing, adaptive
selected-file/investigation modes, evidence checkpoints, isolated checks and
bounded functional repair are available. See the validation report for actual
smoke results, failures and cost limits.
Planning checkpoint: `tool-investigation-plan` in the existing local context store.

## Implementation checkpoint

- Workspace/repository instructions now make ApexCode the default without a
  repeated user reminder. `scripts/apex_work.py` is the canonical cross-directory entry.
- Strict JSON contracts, bounded source search/reads/AST symbols, persistent
  observations, source freshness checks, repeated-action guards and receipts work.
- A fresh entry invocation initializes planning automatically. Evidence resumes
  without replaying completed reads; the host controls available tools.
- Optional immutable check profiles run candidate snapshots in restricted Docker
  containers. Actual failures can trigger bounded, separately audited repairs.
- 105 offline regressions and real Docker acceptance suites for parsing,
  cross-file integration and missing imports pass. A live failed-check replay
  also passed through model repair and re-verification.
- Tiny explicit-file tasks were more expensive with forced investigation, so
  the automatic route now uses a one-call direct mode when the supervisor has
  already selected a small file scope. Broader directory scopes retain tools.
- Fresh workspace sessions discover the default through `AGENTS.md`; this is
  instruction routing rather than a host-level interceptor or model replacement.

Details: [automatic workflow](automatic_apex_workflow.md) and [validation](tool_investigation_validation.md). The symbol tool uses
bounded standard-library AST parsing rather than exposing the older extractor's
unbounded directory scanner. Existing benchmark extraction code is preserved.

## Outcome

ApexCode should investigate a scoped repository, collect evidence, propose a
change, inspect its diff, and revise it using actual check results. Preserve the
original ask, pinned constraints, compact JSON communication, local agent cards,
and existing proposal/apply workflow. Use ApexCode for implementation drafts;
the supervising agent reviews changes and selects verification.

## Automatic ApexCode use (added requirement)

Codex must route coding requests to ApexCode without the user repeating the
model preference. Put the default in workspace `AGENTS.md`, retain the local
repository guide, and provide a single absolute-path entry point that works
from any target repository. The entry point must initialize/resume context,
perform scoped investigation, call ApexCode for the draft, and emit an audit
receipt with actual model-call metadata and proposal hashes. An explicit user
override takes precedence. Keep supervisory review and verification visible;
do not claim host-model replacement or that instructions intercept arbitrary
Codex tool calls. Test entry-point behavior from an unrelated working directory,
model unavailability without silent fallback, and receipt provenance.

## Current foundations and gaps

- `apex_implement.py` supplies selected context, generates proposals, and applies
  them. It does not expose an investigation/observation loop to the model.
- `apex_context.py` persists goals, summaries, plan IDs, and recent conversations.
  Add tool evidence and resumable execution state separately from model notes.
- `agent_cards.py` provides local capability discovery and addressed messages.
  Keep this local transport; no external protocol migration is required.
- `apex_implementation_io.py` validates source paths/hashes and performs rollback.
  Reuse these boundaries for generated proposals.
- `repo_graph_extractor.py` already extracts Python symbols. Its scanning lacks
  strict containment, file-size/count limits, symlink rejection, and explicit
  parse diagnostics. Harden it before reuse.
- `sandbox_daemon.py` executes code strings. Repository-level checks need a
  separate snapshot runner; the existing function is not sufficient unchanged.

## Delivery order

| Phase | Files/responsibility | Completion condition |
| --- | --- | --- |
| 0. Default routing | Workspace/repository `AGENTS.md`; new `scripts/apex_work.py`; model-call receipts | Fresh workspace coding tasks discover one canonical ApexCode route without repeating user instructions. |
| 1. Contracts | New `scripts/apex_tool_protocol.py`; contract tests | Strict, versioned JSON requests/results; malformed and unauthorized actions rejected before dispatch. |
| 2. Read-only investigation | New `scripts/apex_repository_tools.py`; scoped adapter around `repo_graph_extractor.py` | Search, ranged reads, and symbol inspection return bounded evidence from permitted files. |
| 3. Evidence and checkpoints | Extend `apex_context.py`; new evidence store helper if needed | Tool outcomes survive restart, retain provenance, and are invalidated when sources change. |
| 4. Investigation loop | New `scripts/apex_investigation.py`; extend client and CLI | ApexCode can choose a tool, observe its result, and stop with a proposal or an explicit blocker. |
| 5. Check/repair loop | New `scripts/apex_check_runner.py`; proposal integration | Named checks run against an isolated candidate snapshot; failures drive bounded repair. |
| 6. Evaluation and docs | New offline tests/fixtures and live evaluation runner; update guides | Demonstrate multi-file fixes, restart recovery, honest completion, and measured resource use. |

Phases depend on their predecessors. Preserve existing `warmup`, `converse`,
`context`, `generate`, and `apply` behavior throughout.

## Message and tool contracts

Keep `intent`, `ask`, and optional `suggested_response` as the conversational
contract. Add typed `action` and evidence references; keep transport IDs and
routing metadata outside the model prompt unless needed.

```json
{
  "version": 1,
  "intent": "investigate",
  "ask": "Locate the parser failure",
  "action": {"tool": "search_code", "arguments": {"query": "parse_request"}},
  "evidence_refs": []
}
```

Tool results include `call_id`, `status`, a concise `summary`, `evidence_refs`,
explicit truncation metadata, and structured errors. Evidence records contain
relative paths, line ranges, content hashes, and observation times. A hypothesis
is never promoted to a verified fact without a tool observation.

Initial tools:

- `search_code(query, paths, limit)`: literal search first; return matching paths,
  line numbers, and small excerpts. Run search without shell interpolation.
- `read_file(path, start, count)`: bounded text reads with line numbers and hash.
- `inspect_symbols(paths)`: Python AST interfaces and dependencies; explicit
  unsupported-language or parse-error results rather than silent success.
- `propose_patch(files)`: create a proposal through current IO validation.
- `inspect_diff(proposal_id)`: show changes against their recorded source hashes.
- `run_check(check_id, proposal_id)`: select a supervisor-defined check profile;
  the model cannot submit arbitrary executable strings.

Register investigation and verification capabilities on local agent cards. Tool
routing and filesystem/check policy remain enforced by host code.

## Context and execution policy

Preserve pinned requirements verbatim. Archive full tool output locally, pass
only relevant excerpts and references to the model, and support fetching another
bounded excerpt. Distinguish immutable observations from model summaries. Never
hide failures through summarization. Recheck evidence hashes and session revision
before generation, verification, and apply; changed evidence triggers reinvestigation.

Start with configurable limits: 32 tool calls, 3 repair passes, 15 minutes total,
200 lines per read, 4 KiB per normal observation, and 2,000 indexed source files.
These are initial budgets to evaluate, not proven optimal values. Retain the
existing serialized-request/output reserve and measure actual model token counts.
Detect repeated identical actions without new evidence and stop with a blocker.
Persist counters, last completed observation, pending action ID, and candidate
identity so resume does not replay a completed side effect.

Suggested execution states: `investigating`, `blocked`, `proposed`, `checking`,
`repairing`, `ready_to_apply`, and `failed`. A model message cannot mark work
verified. `ready_to_apply` requires real successful required checks tied to the
exact candidate and baseline hashes. Applying remains explicit through the
existing command; a changed candidate requires new checks.

## Verification isolation

Create a fresh snapshot of the current working tree, including permitted
uncommitted changes and relevant untracked files. Do not assume HEAD represents
the user's current work. Apply candidates only inside that snapshot for checks.

Use an isolated execution backend with no network, no host credentials, resource
limits, timeouts, and process cleanup. Resolve named check argv/cwd/environment
from a supervisor-supplied profile captured before model execution. Model edits
cannot alter the check definitions or immutable acceptance tests. The agent may
add regression tests when authorized. Capture exit status, bounded output, full
log artifact, environment identity, and snapshot hash. Missing isolation or
prerequisites produces `blocked`; never silently execute on the host.

## Acceptance tests and live evaluation

Cover traversal/symlink attempts, oversized files/results, bad tool arguments,
stale evidence, corrupt/repeated model responses, check timeouts, unavailable
isolation, concurrent session changes, interrupted/resumed actions, and rollback.
Prove that background omission preserves pinned intent and that edited checks or
invented model success cannot satisfy completion.

Live fixtures should include a cross-file API mismatch, a parsing edge case, and
a missing dependency/import. Compare the present selected-file workflow against
the new tool loop on identical fixtures with fixed hidden acceptance checks.
Report success, regressions, actual prompt/output tokens, tool calls, repair
passes, and elapsed time. Include failed runs; do not assume token savings.

Run existing offline regressions alongside each phase's focused tests. Finish
with a real ApexCode investigation -> proposal -> isolated checks -> repair ->
resume -> reviewed apply demonstration.

## Research informing the design

- [mini-SWE-agent](https://github.com/SWE-agent/mini-swe-agent): small tool/action loop.
- [Aider repository maps](https://aider.chat/docs/repomap.html): ranked symbol context.
- [Deep Agents](https://docs.langchain.com/oss/python/deepagents/overview): planning and filesystem tools.
- [Programmatic tool use](https://www.anthropic.com/research/advanced-tool-use): discover tools when needed and filter results outside model context.

Retain the current Python/SQLite harness for the first implementation. Revisit
framework adoption only if the bounded prototype exposes a concrete missing
capability that an existing framework supplies more simply.
