# Tracing (T-086, C4.3): how a run happened, hashed into the ledger

The ledger proves **what** happened. A trace shows **how**: one span per model call (which unit, which attempt, model, hashes, tokens if the model gave them). The trace file is hashed into the ledger, so nobody can quietly edit it later. Langfuse is the viewer.

## What a run writes
`python tools/demo_checkpoint_a.py --out <new folder> --mock --ledger` now also writes `<out>/trace.jsonl` (OpenTelemetry spans, GenAI names) and sends a copy to Langfuse.
- **Root span** `ectd.run`: run id, mode, model, final status.
- **One span per draft** `writer_call`: `gen_ai.system` (`mock` or `ollama`), `gen_ai.request.model`, `gen_ai.operation.name` (`chat`), and under `ectd.*`: `unit_id`, `attempt`, `passed`, `prompt_sha256`, `messages_sha256`, `draft_sha256`. `gen_ai.usage.output_tokens` only if the attempt record has it. Duration = the attempt's `seconds`.
- **No prompt or draft text, ever** (not even in `gen_ai.prompt` / `input.value`): only hashes. A test checks this in the file and in what Langfuse returns.
- The trace id is the first 128 bits of sha256(run id), so a run's trace can be found from its run id.
- `trace.jsonl`: one canonical JSON line per span (sorted keys, ints for times, LF line ends), ordered by start time.
- The ledger gets a `TRACE` event just before `RUN_END`: relative path, sha256 of the file, span count, trace id. `RUN_START` carries `trace: "yes"`, so removing the TRACE row is also caught. Old runs (T-081/T-082) have no trace and still verify.
- A run with a missing input CSV has no model call, so it writes no trace (RUN_START, RUN_END only, as before).

## `verify --run` checks
| Planted case (tests/test_tracing.py) | Reason |
|---|---|
| (a) one span attribute edited | `TRACE_MISMATCH` |
| (b) a span deleted | `TRACE_MISMATCH` (message: file has fewer spans than the ledger says) |
| (c) a span added | `TRACE_MISMATCH` (file has more) |
| (d) `trace.jsonl` missing, or run started with tracing but no TRACE row | `TRACE_MISSING` |
| (e) hash fits but the signed span count is wrong, or a model call has no span | `TRACE_COUNT_MISMATCH` |
| a second TRACE row, or TRACE not right before RUN_END | `RUN_ORDER` |

## Langfuse (self-hosted, compose profile `trace`)
```
docker compose --profile trace up -d     # web (127.0.0.1:3000), worker, clickhouse, redis, minio; reuses the Postgres, own database "langfuse"
```
- Version 3.225.5 (web + worker), ClickHouse 24.8, Redis 7.4, MinIO from `cgr.dev/chainguard/minio:latest` (the image Langfuse's own compose uses; the free tier has only `latest`). Only the web page is published, on localhost.
- Secrets are in `.env` (never committed; `.env.example` has placeholders). The project and API keys come from `LANGFUSE_INIT_*`; the demo reads `LANGFUSE_INIT_PROJECT_PUBLIC_KEY` / `_SECRET_KEY` (host `LANGFUSE_HOST`, default `http://localhost:3000`). Log in at http://localhost:3000 with `LANGFUSE_INIT_USER_EMAIL` / `_PASSWORD`.
- **Memory (Get-Counter `\Memory\Available MBytes`): 5461 MB before `up -d`, 699 MB right after (containers still starting), 1101 MB a few minutes later.** Plan on about 4 GB for the stack; stop it when not needed (`docker compose --profile trace stop`, run by hand).
- Spans are sent in one call at the end of the run (`OTLPSpanExporter.export`, endpoint `/api/public/otel/v1/traces`, Basic auth). Langfuse ingests in the background; reading back can take some seconds.

## If Langfuse is down or not configured
The run still works and `trace.jsonl` is still written. The console says it plainly: `TRACE: saved trace.jsonl; langfuse: not reachable at http://localhost:3000` (or `not configured`, or the exporter package missing). It is never silent. The ledger does not depend on Langfuse.

## Proof of the first real run
Mock run `evidence/T-086/mock1`, run id `run-8a740e01f8ce`: `verify --run` exit 0; Langfuse API trace id `f6fbe79d68ac95f71d7cdf1a402b536b`, 12 observations, all 12 span ids equal the local file. A copy of the run folder with one span attribute edited: exit 1, `TRACE_MISMATCH`.

## Memory rule (T-087)
Measured on this PC (`\Memory\Available MBytes`): **5461 MB before `up -d`, 699 MB right after, 1101 MB a few minutes later**; plan on about 4 GB for the stack. So: **use the `trace` profile only for traced mock runs, and stop it (`docker compose --profile trace stop`) before any Gemma run.** Gemma and Langfuse together do not fit.

## Hashed files must come back byte for byte (T-087)
The ledger stores the sha256 of `trace.jsonl`, the docx and the html. On Windows git can change line endings on checkout (`core.autocrlf`), which would change those hashes. `.gitattributes` switches that off (`*.jsonl -text`, `evidence/** -text`, `ledger_anchors/** -text`, `*.docx binary`). Check: `git cat-file --filters HEAD:evidence/T-086/mock1/trace.jsonl` hashed with sha256 equals the TRACE sha256 in the ledger (`3f991c5e...bb28d` for run-8a740e01f8ce; checked in T-087).

## Limits
- Spans are made right after the writer loop (like the WRITER_CALL rows), so their start times are reconstructed from each attempt's `seconds`, not measured live.
- Langfuse is a viewer, not evidence: only `trace.jsonl` plus the ledger hash count. Editing data inside Langfuse is not detected (the local file is the record).
- Not a validated system (see docs/LEDGER.md).
