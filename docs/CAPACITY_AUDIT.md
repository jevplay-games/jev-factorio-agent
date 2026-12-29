# Read-only capacity audit and operator-owned remediation

Related: #97; integrated acceptance: #92; tracker: #103.

## Evidence boundary

`python -m jev_factorio.capacity_audit` reads fixed, bounded proc/cgroup-v2
files. It never writes a quota, changes affinity, contacts a hypervisor, stops a
process or restarts a VM. Its default target is the audit process, not an
implicitly discovered controller. Select the controller PID and the **verified
visible** hierarchy through the existing authorized operational channel.

```sh
python -m jev_factorio.capacity_audit \
  --pid "$CONTROLLER_PID" --cgroup-root "$VISIBLE_CGROUP_ROOT" \
  --leaf "$VERIFIED_CONTROLLER_LEAF" --seconds 2 > capacity.json
```

The leaf must be inside the explicitly selected root. No hierarchy scans or
process-argument dumps are performed. A relative cgroup membership that cannot
be resolved inside this view is not proof of a host-level root: resolve that
binding through the operator instead of changing the audit root to an unrelated
filesystem. Repeat separately in an authorized guest and host view when needed.
Do not equate those separately collected samples with a simultaneously aligned
cross-host experiment.

Output contains numeric counters and ordinal hierarchy levels, never cgroup
paths, host names, CPU IDs, process arguments, session identifiers or credentials.
Level 0 is the selected leaf, level 1 its parent. `cpu_max.state` distinguishes
finite, unlimited-at-that-level and unknown. The minimum visible finite quota is
an **upper bound**. Missing ancestors, enclosing VM limits, scheduler contention
or physical host headroom can make available capacity lower. `host_capacity`
therefore remains `unknown`; this tool cannot remotely attest the host.

## Interpretation and comparison

CPU quota and period are microseconds. A quota of 200000 per 100000 represents
at most two aggregate CPU equivalents, not two per advertised vCPU. Cgroup
limits are hierarchical. Keep every level's CPU accounting separate; never sum
ancestor and descendant counters. CPU `throttled_usec` is not emitted as a
percentage of elapsed wall time. CPU sets are intersected with observed process
affinity and published as counts, not topology.

The report preserves each level's sampling duration. Reads are sequential and
not atomic. Missing counters are unknown; counter decreases are resets; replaced
cgroup identities invalidate deltas. `/proc/stat` totals exclude the separately
reported guest/guest_nice fields because they are already included in user/nice.
For the aggregate CPU interval, a decrease in any of the first eight counters,
including iowait, marks the total delta as a reset and the steal fraction as
unknown. A growing sum cannot cancel out a component decrease: the ratio would
combine counters from an unreliable interval. This state does not identify why
a counter decreased. Independent evidence, such as valid cgroup counters,
remains reportable. A zero-progress interval has no steal fraction. With older
samples that lack component values, a directly observed fall in total ticks
with a known shared boot remains a reset. A flat or rising total remains
unknown because missing component history cannot establish continuity. The steal
fraction stays unknown for these unqualified intervals and is never derived from them.
Steal is a fraction of accounting ticks, not a predicted application speedup.
PSI describes stalled-task time; it is neither utilization nor proof that this
controller was blocked. Swap deltas are pages, with page size separately reported;
major faults are not all necessarily swap activity. Memory availability and
ancestor limits are reported separately, not conflated with reserved capacity.

In a comparison report, each `levels[].cpu_max` remains the ending `cpu.max`
observation: it describes the ceiling seen at the end of that sample only.
`levels[].cpu_max_interval` compares the exact quota and period settings seen at
the two sample endpoints for that ordinal hierarchy level. Its state is
`observed_equal` when both endpoint settings were observed and equal, `changed`
when both were observed and differ, and `unavailable` when the comparison could
not be made. The `reason` field explains unavailable comparisons, including a
missing prior observation, changed or unknown boot evidence, a replaced or
unidentified level, or an unknown limit. The bounded `before` and `after`
settings contain only normalized quota and period values.
It does not infer that a level stayed stable between reads. Exact settings are
compared, so different quota/period pairs are reported as changed even when
their CPU-equivalent ratios are equal. Unlimited is an observed setting and
transitions to or from it are changes when both endpoints are otherwise
comparable. Counter deltas keep their independent identity, boot, and timing
rules: a quota change alone does not invalidate a legitimate counter delta.

Record source SHA, configuration digest, workload, initial-save binding,
comparison windows and regression limits **before** examining a treatment.
Collect application wall/process-CPU clocks, science consumption/progress,
manual coal trips and resource samples over aligned declared windows. Change
algorithm and capacity in separate controlled arms; otherwise report a confounded
trend. Do not assume removing a two-CPU quota creates a twofold speedup.

## Reproducible proposal (does not apply a change)

Obtain active and persistent settings using the existing infrastructure owner's
procedure. Preserve their exact private readback and hashes. Normalize a finite
aggregate quota to `{quota_us, period_us}`; represent explicitly verified unlimited
as `quota_us: null`, never use null for missing evidence. This pure function emits
current/proposed settings, numeric preconditions and exact rollback values:

```python
from jev_factorio.capacity_audit import allocation_plan
proposal = allocation_plan(
    current={"quota_us": 200000, "period_us": 100000},  # illustrative, not host discovery
    intended_cpus=3,
    advertised_vcpus=4,
    headroom_cpus=1.5,  # explicit operator estimate, not an attestation
)
```

The example values are a fixture, not a recommendation for any live host.
`preconditions_satisfied` covers numeric allocation/headroom only; `apply_authorized`
is always false. A proposal does not establish authority over other workloads.

For an approved libvirt/QEMU change, the owner must reconcile `global_quota` and
`global_period` (whole domain) rather than confusing them with per-vCPU quotas.
Review active and persistent configuration, ancestor cgroups, affinity and
physical headroom. Review memory pressure and workload placement at the same
time. Store the reviewed change in the canonical infrastructure repository,
link it to #97, and parameterize the domain/service selection outside this public
repository. No private machine hardcodes belong here.

Apply only through that owner's established process, bounded to the approved
workload. Read back active **and** persistent values and the actual ancestor
cgroup. If they disagree, stop acceptance. Preserve the source/treatment and
campaign cutoff. Never restart shared WSL, terminate another session, change an
unrelated workload, or raise a container quota to pretend an ancestor cap is gone.

Rollback is restoration of the exact captured active and persistent quota,
period and affinity using the same owner-controlled process, followed by readback.
It is not a world reset, a recreated campaign or a shared-host restart. Unknown
previous values block automatic rollback planning. No live change was performed
by the development fixtures for this patch.

## Primary references

- Linux cgroup v2: https://docs.kernel.org/admin-guide/cgroup-v2.html
- Linux PSI: https://docs.kernel.org/accounting/psi.html
- Linux proc accounting: https://docs.kernel.org/filesystems/proc.html
- libvirt domain CPU tuning: https://libvirt.org/formatdomain.html#cpu-tuning

## Remaining #97 acceptance

The audit/proposal code and fixtures are not a reviewed infrastructure change.
Canonical infrastructure ownership, live ancestor readback, headroom assessment,
authorized remediation and matched native before/after measurements remain open.

## Malformed-input, epoch and quota-rounding gates

Known memory fields, pressure-row fields and CPU accounting rows must be
unambiguous. Duplicate fields are rejected even when the duplicate values are
equal; the public report marks the affected measurement unavailable rather than
using the last value. Unrelated, unrecognized proc fields are still ignored.
A malformed pressure sample therefore cannot be mistaken for measured zero
pressure, and a duplicate `MemAvailable` cannot inflate the available-memory
readout. No extra runtime/game/transport calls are introduced.
Recognized memory fields require exactly one colon, and available memory and
free swap cannot exceed their respective totals when both are present. Missing
fields and zero values remain valid. Pressure averages use unsigned integer or
decimal proc syntax; invalid samples and their comparison deltas are unknown.
Other resources and independently observed cgroup limits remain available.

Counter comparison requires the same observed, non-missing boot epoch. Cgroup
CPU accounting additionally requires the same observed directory identity and
a positive per-level local sampling interval. Missing epoch/window evidence is
`unknown`; an observed changed identity/boot is `epoch_changed`; a decreasing
counter in a qualified epoch is `reset`. None emits an invented zero delta.
The boot time and inode checks are local continuity guards, **not** host identity
attestation or a cross-host sample-binding contract. They do not prove that a
quota stayed unchanged between sequential reads. Existing schema-1 fields remain
available; older/unqualified inputs can now yield `unknown` instead of a measured
delta. Do not sum nested counters or divide a delta with no valid time window.

The audit/proposal supports CFS periods from 1,000 through 1,000,000 microseconds
and finite quotas of at least 1,000 microseconds. Invalid current settings cannot
be used to promise a valid rollback. Requests whose rounded quota is below the
supported minimum are rejected, not silently raised. Other scheduler classes,
nonstandard controllers and external host restrictions still require operator
qualification. See [CFS bandwidth control](https://docs.kernel.org/scheduler/sched-bwc.html)
and [cgroup v2 CPU](https://docs.kernel.org/admin-guide/cgroup-v2.html#cpu).

`allocation_plan` rounds the supplied decimal CPU request upward to an integer
number of quota microseconds, then computes required additional capacity from
that **actual proposed quota**. It compares exact rational quantities for the
headroom gate rather than a rounded floating-point approximation. For example,
with current quota/period `200000/100000`, a request for `2.000001` CPUs needs
quota `200001`, an increase of `0.00001` CPUs. Declared headroom `0.000002` is
insufficient, even though it exceeds the unquantized requested increase. Exact
headroom `0.00001` passes the numeric check only. The original current/rollback
values are detached copies and remain unchanged; `apply_authorized` stays false.
The additive `requested_cpu_equivalents`, `proposed_cpu_equivalents` and
`quota_rounding` fields make this distinction explicit. This is not an authorized
infrastructure change or a claim that declared host headroom was measured.

Regression command (temporary proc/cgroup fixtures, no native game):

```sh
PYTHONPATH=src python -m pytest \
  tests/test_capacity_audit.py tests/test_capacity_audit_integrity.py -q
```

These corrections do not implement or qualify the separately reported detailed
host-audit continuation, perform active/persistent libvirt readback, or finish
#97/#92 operational acceptance. Keep those source and infrastructure-owner gates
separate from this bounded correction to the merged audit API.

## Directory continuity within each sample

Each level's directory identity is read before and after its quota, accounting,
cpuset and memory files. Both reads must identify the same directory. Missing
metadata, observed removal/replacement or symlink substitution invalidates that
whole level: its identity, quotas, counters, cpuset and memory values become
unknown. Mixed values cannot contribute a capacity ceiling or a measured counter
delta. Independently validated ancestor levels remain available, while the
visible quota hierarchy is marked incomplete.

These local device/inode checks are not an atomic snapshot or a lock. They do
not detect a replacement that returns to the original identity between checks,
prove that settings remained constant, or attest a remote host. Sequential-read
and host-capacity limitations still apply. No host or game state is changed.

`tests/test_capacity_sample_identity.py` uses private filesystem fixtures to
replace, remove or substitute a symlink at every level-file read boundary; it
also covers unavailable directory metadata and unchanged-directory controls.
Run it with the two existing capacity-audit suites before publication.

## Target membership continuity (source follow-up, native acceptance pending)

A stable cgroup directory does not prove that the selected process remained in
that cgroup while its files were sampled. The reader now brackets the complete
sample with two bounded reads of the selected process's unified-v2 membership.
There must be exactly one live, absolute v2 membership without control characters
or out-of-namespace parent traversal. Missing, duplicate, malformed or deleted
membership is unavailable, not evidence of an unlimited host or a root binding.

With automatic leaf discovery, an observed change or unavailable membership
invalidates all target-derived hierarchy levels and the sampled affinity. System
memory, CPU, PSI and VM counters remain independently available. This prevents an
old cgroup's ceiling being combined with a later process-affinity observation.
With an explicit `--leaf`, its independently validated cgroup rows remain usable,
but affinity is excluded unless both membership reads match that selected leaf.
`capacity.scope` labels such unmatched explicit data
`explicit_cgroup_not_bound_to_target`: its upper bound belongs to the selected
cgroup, **not a verified claim about the selected process**. Existing per-level
inode/boot/counter-continuity checks remain in force.

`target_binding` publishes only bounded state and selection labels, never the
membership path. Membership continuity and process identity are separate
claims. Matching membership reads alone establish only `observed_stable` cgroup
membership; they do not establish PID reuse protection. Matching PID and start
ticks at both sample boundaries are bounded evidence only: a replacement within
one clock tick can have the same token. Changed tokens show replacement even
if cgroup membership is unchanged or boot evidence is missing. Matching tokens
require a known matching boot to report an observed match. Missing, malformed or
unavailable process metadata leaves identity unavailable. The report's `process_state` distinguishes
`observed_match`, `replaced` and `unavailable`; `pid_reuse_checked` remains false
because these reads cannot rule out reuse. They do not prove a single-tick
snapshot, stable quota/affinity throughout the interval, or absence of an unseen
move-and-return.

Across a comparison interval, compare endpoint identity evidence as well as
membership evidence. Matching tokens provide only bounded continuity evidence;
observed replacement means the samples refer to different process instances; missing or
legacy identity evidence remains unverified. Do not attribute the later
process's affinity to the earlier instance; comparison output suppresses its
affinity count when replacement is observed. Matching tokens cannot rule out a
same-tick replacement, so retained affinity carries that limitation. Report only bounded
identity state: never disclose PIDs, start times, process arguments or private
paths. Legacy samples retain numerical fields with
`legacy_target_binding_unverified`; no missing binding or identity is reported
as a measured zero or newly verified process. Unknown bindings or identity must
not be used as an acceptance pass by a consuming report.

The change adds exactly one membership-file read per new sample. There is no
retry loop, hierarchy scan, host write, controller/game call or change to quota
proposal arithmetic, authoritative checkpoint state, or campaign treatment.
The implementation is a read-only measurement correction, not capacity
remediation or a native performance result. Reconcile with any separate
host-audit continuation before publishing the shared module.

Reproduce with temporary proc/cgroup fixture files:

```sh
PYTHONPATH=src:tests python -m pytest \
  tests/test_capacity_target_membership.py tests/test_capacity_audit.py \
  tests/test_capacity_audit_integrity.py tests/test_capacity_sample_identity.py -q
```

The kernel's cgroup-v2 documentation describes both process migration and the
`0::$PATH` membership format, including namespace-relative parent traversal and
deleted memberships: <https://docs.kernel.org/admin-guide/cgroup-v2.html>.
No process migration is performed by these tests; only disposable fixture files
are changed at known read boundaries. Repeat the actual controller/host audit
through the existing operational owner for #97/#92 acceptance.

## Membership across a comparison interval

`target_binding` and `capacity.scope` describe the final sample. The separate
`interval_target_binding` assesses the bounded endpoint evidence from both
samples. Two individually stable membership reads do not establish that the
same leaf was selected at both endpoints. With matching selection modes and a
known unchanged boot, matching retained leaf directory identities give
`observed_stable`; different identities give `changed`. A binding observed to
change within either sample also gives `changed`, while a changed boot gives
`epoch_changed`. A stable binding at one endpoint and an unbound selection at
the other gives `changed` when the boot and explicit leaf identity match.
Otherwise explicitly unbound selection is `explicit_unbound`. Missing or
legacy bindings, incompatible selection modes, missing boot or leaf identity
leave continuity `unknown` when no stronger evidence applies. No path, inode,
boot epoch or arbitrary binding metadata is included in the report.

This assessment does not modify the final capacity view or invalidate separately
qualified ancestor counter deltas. Those deltas describe each cgroup level, not
controller-specific activity. Endpoint checks are sequential, not atomic: they
cannot detect a move and return between reads, prove unchanged settings or
protect against PID reuse. They are not host identity attestation or a native
acceptance result.

## Hierarchy depth budget

The audit supports at most 64 visible cgroup levels including the selected
root. Oversized automatic membership is rejected before constructing or
resolving its path. A resolved leaf is also walked only as far as the budget,
with containment under the selected root checked separately. If the process
membership is too deep to bind, an independently selected explicit leaf can
still be sampled; the binding is unknown and process affinity is excluded.
An oversized membership observed at the end of a sample likewise makes the
binding unavailable. These limits do not change any cgroup policy.


## CPU accounting row validation

`/proc/stat` aggregate CPU accounting is parsed independently from per-CPU
rows. Aggregate deltas remain usable when per-CPU records are absent, malformed
or ambiguous. Infer advertised CPU count only from fully validated per-CPU
records; each row must have a canonical numeric CPU identifier and valid
unsigned accounting counters. A zero-padded identifier such as `cpu01`
invalidates per-CPU inference even without a `cpu1` row. Sparse numbering is
valid: the count is the number of distinct valid
records, not the largest CPU suffix plus one. Malformed per-CPU counters or
aggregate-only input therefore leave the per-CPU count unknown while preserving
valid aggregate accounting. This CPU accounting evidence is distinct from
process affinity and from cgroup quota limits. Independently observed cgroup
limits remain available when `/proc/stat` per-CPU evidence is unavailable.
