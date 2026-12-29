# Negotiated atomic observation v2 — issue #94

## Delivery and evidence boundary

This is an opt-in continuation of `consolidated_observations`, not a claim that a
running controller was upgraded. The actual Python adapter and Lua observer have
fixture coverage; the Lua fixtures use a synthetic Lua 5.2 engine, not Factorio.
The runtime targeted for native qualification is the existing 2.0-based adapter.
No blanket 1.1, Space Age, modded-map or future-API compatibility is claimed.

The non-consolidated backend and unsupported adapter combinations retain their
legacy reads. A newly installed consolidated adapter must read back the exact
`JEV_ATOMIC_READY|2` marker. Missing/malformed negotiation raises before use. Once
negotiated, malformed snapshots fail; they never cause silent legacy reads or
return an empty inventory placeholder. Old `observation.lua` v1 remains available
for its existing tested adapter path. A live treatment must not be toggled in
place to force this path; use the existing authorized source/configuration handoff.

## Single-command contract

The v2 command captures the existing fair-control heartbeat, actor position and
main inventory, the complete currently composed campaign observation, bootstrap
state and discovery evidence in one synchronous Lua command. It checks a common
game tick. There are no parallel calls or `send_commands` atomicity claims.
`fair.observe` still renews its existing bounded action lease; the read neither
starts movement/mining nor changes ownership, receipts, inventory or research.

Python checks session, character unit, force, surface, tick monotonicity, player
binding, speed/pause state, finite positions, inventory types, bootstrap identity,
query bounds and cache counts before publishing the result. Craft-job inventory
must match this same snapshot exactly; a decorator cannot overwrite it with a
conflicting count. Receipts and all existing capability fields are preserved and
still pass through the controller's ownership/receipt/action validators.
The FLE backend publishes discovery, drill, pending-journal and native identity
state only as part of an accepted complete read: decorator or final verification
failure restores their exact previous values, including absent first-use fields.
Attempted-read profiling remains available after a rejection.

When `acceptance_runtime.player_index` is supplied, it must be an integer from 1
through 2**53 - 1. The observer binds the first index only after the entire
snapshot validates; later observations must supply the same index. Older snapshots
may omit it until binding occurs. The existing session/actor/surface/force identity
and its consumers are unchanged.

An isolated base-only Factorio 2.0.77 diagnostic on 2026-09-28 exposed its
empty-sequence encoding: a bootstrap with no placed drills or chests emits
`placed_entities: {}`. Python normalizes exactly empty objects at the known
`bootstrap.placed_entities` and `factory.researched` list boundaries. Nonempty
objects, malformed lists and missing pinned drills still fail before publication;
no legacy fallback occurs. A privacy-scrubbed native envelope is replayed offline by
`tests/test_atomic_native_empty_sequences.py`. This establishes the empty-world
wire contract, not paid gameplay, performance or complete native acceptance.
The researched sequence accepts up to the catalog limit of 5,000 distinct names;
duplicates and larger sequences fail before publication. Existing envelope byte
limits and other map bounds still apply.
The primary snapshot JSON rejects repeated object members at any depth,
nonfinite numbers (including overflow), and nesting beyond the parser's
recursion limit. Invalid JSON fails before coherent state is published; the
optional sidecar policies are unchanged.

The FLE actor-state RPC, standalone fair-control RPC, actor/chest inventory
helpers, broad FLE entity conversion and water/oil `nearest` helpers are absent
from the negotiated observation path. This does **not** remove fresh pre-dispatch
or receipt-verification observations. An action can still make its ordinary
native/FLE calls. It does not make a shared RCON client safe for concurrency.

## Bootstrap and discovery bounds

Bootstrap reads at most 129 native entities, only same-force burner drills and
wooden chests within 1,000 tiles. More than 128 fails closed, not a truncated
"complete" world. The first selection is deterministic by native unit; subsequent
observations pin it. Missing/replaced/out-of-scope pinned drills fail, preventing
silent adoption of another producer. A bootstrap drill placed by FairActions
retains its returned native unit. Its later fuel insert checks that unit again
before payment. This is a read binding, not proof of paid factory ownership.
The existing ownership contract alone authorizes production/route mutations.

The five raw-resource positive targets retain the existing fair cursor-selectable
search, over generated terrain around the campaign origin (maximum 1,024 tiles).
The decoder requires each raw target to be inside the origin-centered circle of
32 tiles per reported exploration chunk, including its boundary. A supplied
radius must be an integer from 1 through 32; compatible envelopes that omit it
use the 1,024-tile ceiling. These coordinates are discovery evidence only and
do not authorize dispatch.
Each cache hit rechecks validity, amount, minability, unit, surface and cursor
selectability. Cache keys include session, actor, surface, force, exploration
radius, generation and a 16-tile movement cell. Expiry is 1,800 ticks. Absence is
not cached. Reattachment/restart drops the cache. Topology/mining/unknown action
attempts invalidate generation before dispatch, including ambiguous failures. Direct
input-route, output-buffer, mining-outpost, solid-route and cell-site construction
validate locally and advance the observer epoch before native preparation;
forwarding decorators propagate this to the observer without keeping a shadow epoch.

Water and oil are fresh bounded witnesses, **not globally nearest resources**.
Each query is capped at 129 results within 256 tiles of the actor. Oil overflow
is unknown; water may use a bounded vanilla water/deepwater tile witness. Anchors
outside that scope and unsupported tile types remain unknown. They never credit
material or authorize placement; normal native placement and reach checks remain.

The later, versioned expanded-oil observer keeps water at 256 tiles and searches
oil at 256, 512 and at most 1,024 tiles, stopping at the first nonempty result.
Its exact profile, decoder bounds and owner-only retained-session migration are
documented in [OBSERVATION_ANCHOR_V3.md](OBSERVATION_ANCHOR_V3.md). The earlier
256-tile installed profile remains recognized and is never silently upgraded.

Global native factory surveys already required for connector/ownership semantics
are retained. The existing fair raw-resource search is radius-bounded, not newly
capped by this change. No reduction of all native engine query cost is asserted.
These constraints must be included in matched native workloads and acceptance.

## Reproducible checks

```sh
PYTHONPATH=src PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest \
  tests/test_atomic_observation.py tests/test_atomic_observation_lua.py \
  tests/test_atomic_native_empty_sequences.py \
  tests/test_campaign_observation.py tests/test_observation_inventory_reuse.py \
  tests/test_fair_actions.py
PYTHONPATH=src python benchmarks/benchmark_atomic_observation.py --samples 100
```

The benchmark drives the actual Python adapter paths with fixed fake transport,
checks equal game facts (excluding versioned protocol/bounds/anchor diagnostics),
reports the anchor diagnostics separately, and records
logical RPC/helper counts, response envelope bytes, CPU/wall distributions and
source hashes. It excludes real server work/network/FLE conversions, so its timing
is not native latency or a speedup estimate. Native Lua fixtures separately cover
positive/negative caching, discovery invalidation, bootstrap, bounded queries and
wire-to-Python contract compatibility. Profile wall residuals are not CPU/network.

## Required native and delivery gates

Before production, independently review and SSH-sign the exact source, pass hosted
checks and merge normally. Qualify the v2 schema against the deployed game/FLE
versions and a controlled isolated save, all consolidation/craft-job combinations,
empty/bootstrap and mature factories, depleted targets, missing components, receipt
failures and restarts. Retain identical observations/action mix in before/after
comparisons; publish logical call counts separately from measured transport packets,
CPU/wall/bytes, cache hit/miss, source/dependency/configuration and resource pressure.

Preserve the original campaign identity, treatment, pending receipts, failure
history and cutoff during an authorized handoff. Resolve old incidents using their
exact recorded native source before upgrading; never rewrite a pending receipt or
pretend new Lua has the old digest. Roll back through the same owner-controlled
handoff, with no world reset or shared-host/WSL restart. The full useful-science and
research window in #92 remains required; no fixture or source merge substitutes.
