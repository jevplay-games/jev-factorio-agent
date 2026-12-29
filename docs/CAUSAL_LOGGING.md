# Causal controller instrumentation (research-plan PR 2)

## Scope and activation

Opt-in tracing records the existing flat and hierarchical controller execution;
it does not introduce a new policy, observation, retry, sleep, checkpoint field,
or gameplay verification rule. Existing `--log-file` records, returned dictionaries,
stdout, and current checkpoint formats retain their behavior.

```sh
python -m jev_factorio --controller hierarchical --backend mock \
  --mock-model --target bootstrap_mining --steps 40 --tick-seconds 0 \
  --checkpoint /tmp/causal-memory.json --log-file /tmp/causal-legacy.jsonl \
  --run-dir /tmp/causal-run
```

Use fresh paths. `--run-dir` is never appended to, resumed, truncated, or repaired.
The directory contains `manifest.json`, `events.jsonl`, and `integrity.json`; none may alias a
legacy log or checkpoint. CLI validation runs before backend initialization.
Without `--run-dir`, there is no research-file creation, research clock sampling,
trace UUID allocation, or additional backend/model call. Trace IDs use UUIDs,
not the gameplay random-number generator.

The producer uses the canonical research core from PR #5, including its manifest,
integrity seal, strict verifier, credential filtering, and output-alias guards.
The attempt diagnostics from PR #3 and supervisor context from PR #7 compose
with this instrumentation. External hash anchoring, replay, analytical exports,
and experiment aggregation remain separate consumers.
Controllers depend on the small synchronous `EventSink.emit(event_type, payload)`
protocol without changing policy.

## Event contract

Every disk event has schema `jev-factorio.event.v1`, run ID, contiguous sequence,
UTC, process monotonic time, type, payload, previous hash, and its own hash. The
manifest's canonical SHA-256 anchors the first event. Hashes cover sorted-key,
compact ASCII-escaped JSON excluding the event's own hash, using the canonical
core's domain-prefixed SHA-256 rules. Payloads are detached copies;
a custom sink cannot mutate the controller's state, requests, or answers.

| Event | Captured evidence |
|---|---|
| `step_started`, `step_finished`, `step_failed` | Controller iteration and uncaught failure, without changing retries or exceptions. |
| `observation` | Existing observation result, phase, full snapshot, or sanitized observation failure. |
| `observation_validated` | Existing hierarchical session, tick, model/backend, and numeric checks succeeded. |
| `candidate_set_created` | Existing compiler output/blocker or flat question batch, in original order. |
| `candidate_set_filtered` | Hierarchical candidates remaining after the existing failure-budget filter. |
| `model_request`, `model_response` | Exact evaluate-boundary state/questions and unvalidated answers, requested/resolved model, usage, or sanitized failure. |
| `decision` | Actual selected plan/action, source, confidence floor, utilities, abstention or fallback after existing interpretation. |
| `plan_committed`, `plan_failed`, `plan_progress` | Existing plan commitment, failure, or advancement over already satisfied steps. |
| `precondition_checked` | Existing fresh-observation precondition result. |
| `checkpoint_written` | Existing checkpoint call; `persisted=false` when no checkpoint path was configured. |
| `action_prepared`, `action_returned` | Write-ahead intent and actual call result/error, parameters, plan/step, and action identity. |
| `verification`, `pending_expired` | Existing predicate result and pending-work budget expiration, not tool success text. |
| `goal_checked`, `goal_activated`, `goal_completed` | Existing goal predicate calls and actual milestone transitions. |
| `background_job_admitted`, `background_job_observed`, `background_job_completed` | Existing receipt admission and observation result, with durable attempt identity where available. |
| `run_started`, `run_finished` | Sink lifecycle; finishing a trace is not winning the game. |

`observation` records are initially labelled `not_yet_validated`. An invalid
session/tick observation is evidence of a failed read/validation, not permission
to act. Flat control has no comparable validation or postcondition verifier;
its `verification.verified` is explicitly `null`. No new flat milestone predicate
or game read is introduced to fill that gap.

Model requests are captured where `evaluate` is actually called, **after**
question budgeting. Generated, failure-filtered, and actually offered candidates
can therefore be distinguished. A budget rejection emits no model call. Raw
answers are captured before answer validation; malformed/nonfinite values do
not become valid authorizations. Python tuples become JSON arrays, matching
request serialization. Unknown or redacted values are explicitly represented.
Mock calls retain `is_mock=true`; neither their timings nor milestones are native
Factorio or live-provider benchmarks.

## Correlation and restart limits

Each trace has a unique `trace_id` plus observation, decision-cycle, model-call,
and action IDs. `decision_id` names a controller iteration, **not** a claim that
a model was queried. Committed-plan steps and pending polls do not create
phantom model decisions. `plan_id` remains the existing plan ID; separate action
IDs distinguish actual dispatches of the same plan step.

Pending polls link to the original action within one trace. The mock backend's
already-existing idle calls are recorded separately as `role=mock_clock_advance`,
with `related_action_id` pointing to the pending action. They are not retries
of the pending mutation.

Checkpoint schema 2 retains the existing durable attempt identity. After reconstruction, the old action ID is not
invented: verification uses `action_id=null`, `action_origin=checkpoint_or_external`
and the captured plan, step index, and started tick. Use a **new** run directory
when restarting. The optional `attempt_id` joins the existing checkpoint identity
across reconstruction without inventing an old trace-local action ID. Legacy
background work without attempt evidence remains unknown. Trace evidence never
authorizes replay or replaces native transfer receipts.

`supervisor_provenance` carries a detached copy of the validated context frozen
when the controller is constructed: supervised run, segment, execution, and code
revision. These IDs remain separate from the canonical research run ID. The
supervisor audit remains a separate journal, not part of the research hash chain.

## Timing and behavior equivalence

`duration_ns` uses `perf_counter_ns()` immediately before and after the existing
operation. Payload capture, redaction, serialization, and event fsync are outside
that operation's measured duration. This covers observations, candidate compilation,
model evaluation (including client HTTP/decoding), actuation, existing predicate
checks, plan advancement, and existing checkpoint writes. Error paths also carry
durations. There is no extra model evaluation or backend observation for timing.

This is **logical/call-sequence equivalence**, not zero-overhead instrumentation.
Synchronous persistence adds unmeasured wall time and can change an independently
advancing live world's tick at the next existing observation or how many decisions
fit an existing deadline. No native speedup, unchanged real-time trajectory, or
end-to-end performance result is claimed. The run loop, sleep values, request
budgets, precondition rules, confidence gates, actuation parameters, postconditions,
and timeout/poll budgets are unchanged.

## Durability and failure semantics

The existing hierarchical order becomes:

```text
existing pending assignment
existing durable checkpoint
checkpoint_written event
fsync(action_prepared)
existing act()/execute() exactly once
action_returned event
existing returned-state checkpoint
existing observation
existing predicate -> verification event
existing state/goal updates and checkpoint
```

Every built-in sink event is flushed and fsynced before `emit` returns. On POSIX,
new directory entries are fsynced at initialization, including newly created
parents. Python offers no portable Windows directory-fsync equivalent; the manifest
reports `durability=file-fsync-only` there. Actual persistence still depends on the
filesystem/device honoring fsync. No cross-process/shared-writer use is supported.

A preparation logging failure prevents the next mutation. A logging failure after
dispatch preserves the original pending checkpoint, and is not misclassified as
a provider outage or ambiguous backend exception. The trace is poisoned so later
steps cannot silently continue unlogged. If logging a primary exception also fails,
the primary exception is preserved, but the poisoned trace still blocks later work.
This deliberate opt-in fail-stop behavior is the exception to behavior equivalence
under recorder failure. There is no automatic replay, checkpoint reset, truncation,
repair, or logging-error retry.

`action_prepared` proves recorded **intent**, not that Factorio received a command;
`action_returned` proves a call returned, not its postcondition. A failed observation
leaves pending work for the original reconciliation path. Flat control gains durable
intent but does not acquire a recovery checkpoint or replay guarantee.

```sh
python -c 'from jev_factorio.research_log import verify_run; print(verify_run("/tmp/causal-run"))'
```

This verifier is read-only. Chaining detects modified/reordered/missing interior
records and partial trailing lines. An entirely removed suffix or a rewritten
whole chain cannot be authenticated without an independently trusted head. A
`complete` verifier result means sealed trace closure only; inspect its outcome and controller
status separately.

## Persistent-wait legacy log lines

With `--persist-recoverable-blocks`, unchanged waits issue no model request and dispatch no
action. Their JSONL rows can still be large because they repeat decision and observation facts.
The legacy gameplay writer and dashboard `decision_recorded` writer now use a shared lossless
delta format for these wait rows. A delta stores changed values inline and references unchanged
JSON subtrees in the most recent full anchor using the subtree digest and path. The expanded row
is checked against its canonical digest before readers use it. Boolean, integer, and floating
point values retain their JSON types; changed ticks, receipts, evidence, and decisions are never
silently reused from an older row.

Both logs keep the first `alternative_batch_limit_waiting` evaluation in full, even if recovery
reports the batch limit without a new model call. Later blocked, observation-only waits can use
lossless deltas. The dashboard preserves this phase rather than reporting it as `unknown` or
as exhaustion of all alternatives.

An anchor is scoped to the gameplay session, process, source revision, or dashboard run and
session. Readers reject missing, mismatched, malformed, or tampered anchors. The writer emits a
new full anchor at least every 12 rows or 512 KiB of intervening stream data, and whenever the
current identity changes or a delta would not save enough space. These limits also keep an anchor
inside the dashboard reader's 2 MiB tail window. If a dashboard reader starts in the middle of a
delta chain or cannot reconstruct a row, it clears stale decision state and reports a feed gap
until a new full anchor arrives. Offline evidence readers reconstruct rows before projecting or
measuring them; raw-file hashes continue to bind the encoded file bytes. Model, action, and
hash-chained research events remain full records.

Full rows and decoder expansion are bounded before copying an anchor or referenced subtrees:
one row may use at most 16 MiB of canonical JSON and one million JSON values. The physical line
has a separate byte limit; escaped text can make the canonical form larger than the input line.
Materializing a JSONL stream is capped at 512 MiB of reconstructed rows. Skipped blank lines still count toward an anchor's byte/row retention
window. The gameplay writer uses LF explicitly so its recorded byte count matches the bytes on
disk on Windows as well as POSIX systems. Before each gameplay append, the writer checks the
opened file's device, inode and size against the last successful append. A changed file or
unexpected size starts a new full anchor; an append or close failure discards the reference.
A partial line is not repaired, and concurrent writers are not supported.

Historical `persistent_wait_repeat` omission-marker rows from the earlier format remain readable
as opaque legacy rows; their omitted fields cannot be recovered retroactively. The new writer
does not emit omission markers. The research event stream is unchanged, and this codec alone does
not establish a live storage reduction or deployment result.

The sanitized baseline in `docs/WAIT_RECORD_CAPTURE_MEASUREMENTS.json` confirms exact readback of
the captured payload objects. It has no complete legacy gameplay wait pair, and its dashboard wait
rows lack the source revision needed for safe anchors, so measured compression in that capture is
zero. A future source-bound run is required to measure actual wire savings.

## Secrets and publication

No raw argv, environment dump, headers, URLs, client object, or exception body is
captured. Errors use a fixed category vocabulary and optional bounded HTTP status.
Known client/CLI credentials, credential-named fields, and Bearer strings are
redacted. Nonfinite numbers use an `invalid_numeric` tag. Opaque values are labelled,
never stringified. Failure events do not inherit prior model usage or resolved IDs.

Snapshots, questions, model answers, and backend results are still data-bearing
artifacts. Unknown credentials in arbitrary free text cannot be guaranteed absent;
review files before publishing them. Existing legacy log contents are intentionally
unchanged, so these additional research-log redaction rules do not retrofit old logs.

## Offline validation

`tests/test_causal_trace.py` compares logging off/on for flat control and hierarchical
`jev`, `deterministic`, and `hybrid` policies under normal, abstaining, malformed,
and timeout responses. Comparisons include exact checkpoint-write bytes, legacy JSONL,
stdout, returned records, ordered backend calls, model requests, and final snapshots.
Diagnostic UUIDs and clocks are fixed independently for each test run; production
attempt identity and timing generation remain unchanged.
Tests also cover durable pre-dispatch intent, recorder/checkpoint faults, lost
acknowledgments and observations, resume without replay, false success text,
precondition changes, permanent/transient HTTP failures, malformed answers, bounded
candidate requests, factory execute parameters, timing isolation, interrupt handling,
redaction, and aliased output paths.

`tests/test_causal_native_integration.py` exercises the offline native-contract
fixtures for background work, input belts, output buffers, the composed mixin
stack, fault barriers, and simultaneous dashboard logging. No live
Factorio/provider calls, world reset, active-campaign changes, deployment, or
supervisor intervention are part of these tests.

Report local tests separately from the hosted Python 3.10/3.12 and Chromium gates.
Passing offline tests does not establish native
rocket completion, provider latency, or durability under every power-loss scenario.


Wait delta writers choose the smallest canonical encoding among the existing
inline, reference and recursive typed nodes. Small unchanged values can cost
less inline than a path and SHA256 reference; changed small objects can also
cost less inline than one node per field. Reconstruction still returns the
complete original typed JSON record. The version, decoder grammar, checksums,
source/session scope, 12-row and 512 KiB anchor windows, and reconstruction
limits are unchanged. When nesting would make a typed node or its envelope exceed
the JSON depth limit, the writer selects a legal alternative or writes a full
record, which becomes the next eligible anchor. Invalid or excessively nested
source records remain errors. Model, action and research records retain their existing
full-record behavior. Size savings depend on the recorded workload and do not
establish native latency or throughput improvement.


An offline replay of seven retained native gameplay records (one verified
pickup, one blocked decision and five waits) used the same compact physical
serializer and identical writer/reader limits for the baseline and change.
Every decoded record matched its original canonical typed JSON bytes.

| Replay | Total physical bytes | Five wait rows emitted as deltas |
| --- | ---: | ---: |
| Previous encoding | 1,279,611 | 3 |
| Minimum-cost typed nodes | 651,690 | 5 |

Changed wait lines were 48,182–48,746 bytes in this replay. The original native
log uses different full-record serialization, so these paired replay totals
must not be reported as a deployed native before/after measurement. This is
retained-data size and reconstruction evidence, not a latency, throughput or
live deployment result. Full records still anchor the bounded reference window.
