# ApexCode planning context and communication

## Decision and research

Use compact JSON with checkpointed, selectively replayed context. No framework
has a defensible universal claim to the fewest tokens: results depend on the
model, data shape, decoding constraints, and retry rate.

| Option | Role | Decision |
| --- | --- | --- |
| [LangGraph memory](https://docs.langchain.com/oss/python/langgraph/add-memory) | Checkpointed conversation state, trimming, summaries | Adopt the pattern using local SQLite; no LangGraph dependency is installed. |
| [TOON](https://github.com/toon-format/toon) | Compact serialization, particularly for repeated tabular records | Do not replace the requested JSON conversation contract. |
| Compact JSON | Native schema-constrained Ollama output | Use for requests, responses, and working context. |

TOON's published token benchmark uses `o200k_base`, rather than ApexCode's
Qwen tokenizer, and distinguishes retrieval testing from generation testing.
See its [benchmark methodology](https://github.com/toon-format/toon/blob/main/benchmarks/README.md).
An independent [agent-loop study](https://arxiv.org/abs/2605.29676) found that
format savings could introduce accuracy and parsing penalties. Format size
alone does not establish end-to-end efficiency.

## JSON conversation contract

From the repository root:

```bash
python3 -m scripts.apex_implement converse --session feature-1 --message \
  '{"intent":"plan","ask":"Implement the requested feature","important":["Preserve the public API"],"background":["Unrelated discussion"]}'
python3 -m scripts.apex_implement context --session feature-1
python3 -m scripts.apex_implement generate --session feature-1 --step 1 \
  --file scripts/example.py --output scratch/feature-1.json
python3 -m scripts.apex_implement apply --proposal scratch/feature-1.json
```

Replace the example task and file path with the actual scope. Requests require
`intent` and `ask`; `suggested_response`, `important`, `background`, and `complete`
are optional. Responses contain `intent`, `ask`, `suggested_response`, `summary`,
`important`, `background`, and newly proposed `plan` steps, plus session/revision
metadata. They describe proposed actions, not execution results.

Only after supervisor-selected checks pass, record completed step IDs explicitly:

```bash
python3 -m scripts.apex_implement converse --session feature-1 --message \
  '{"intent":"continue","ask":"Suggest the next action","complete":[1]}'
```

`--task` can refine a selected step. A step must exist and remain pending.
`--attempts` controls bounded structural/syntax repair (default 3; maximum 5).
It does not automatically run or repair functional tests.

## Context policy

SQLite checkpoints default to `scratch/apex-context.sqlite`; `--state` overrides
the path. Database/output paths are relative to the invoking working directory
and must be inside `--root`. Sessions are scoped by repository root and ID.
Reuse a session for the same objective; create another for a new objective.

- Preserve the original goal and user-pinned `important` facts verbatim.
- Keep model summaries and inferred notes separately; they are not verified facts.
- Retain stable plan IDs and the last two concise exchanges.
- Archive full turns and background locally; omit background from model requests.
- Reject conflicting checkpoint revisions rather than overwriting newer progress.
- Fail on excessive pinned context rather than silently dropping constraints.

Summaries are lossy. Pin hard requirements explicitly in `important`. A compact
request's serialized bytes are conservatively bounded to reserve output space;
this bound is not an exact tokenizer count. The model profile uses a 32,768-token
context and an 8,192-token code-output ceiling.

## Verification and limits

The December 12, 2026 live two-turn smoke session reported these actual Ollama
`prompt_eval_count` values with the same read-context system prompt:

| Representation | Prompt tokens |
| --- | ---: |
| Full history, formatted JSON | 794 |
| Full history, compact JSON | 629 |
| Selected working context, compact JSON | 548 |

That is 31% below formatted history and 13% below compact history for this small
session, not a general benchmark or a comparison against TOON. Local evidence is
in ignored `scratch/planning-smoke/`, including `token-counts.json`. Generated
`stable_unique` code passed five order/mutation/edge checks; ApexCode then used
the retained session to generate a test file whose seven unittest cases passed.

The model was rebuilt from its installed `qwen2.5-coder:14b` base with a
JSON-compatible system prompt; the old tag is preserved as
`apex-coder-14b-before-harness-fix-20261212`. This changes serving configuration,
not trained weights. Root `Modelfile` matches `configs/ollama/Modelfile.apex-coder-14b`.

Apply preflights paths, hashes, and Python syntax, then stages sources and backups.
Caught write errors roll back completed replacements; failed recovery retains
backup paths in the error. This is not crash-atomic and does not replace version
control or code review. Run focused regressions with:

```bash
python3 -m pytest tests/test_agent_cards.py tests/test_apex_implement.py tests/test_apex_context.py -q
```
