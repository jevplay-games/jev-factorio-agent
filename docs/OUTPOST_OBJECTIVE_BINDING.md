# Preserve a qualified manual outpost alternative's objective

V39 completed twenty logistic science packs and inserted them into the lab,
advancing Concrete research from 8% to 16%. The next production batch stopped
after crafting a wooden chest for a proposed copper mining outpost. This was a
strict decision hold, not a controller crash or VM outage.

The current frontier contained the proposed outpost and a manual copper gather.
The native/catalog validator qualified the gather as an immediate input to the
twenty-automation-science target. Its compiler provenance remained `lookahead`.
The objective projector accepted only a power-specific promotion, so it omitted
the gather from `local_objective.candidate_targets` despite retaining its valid
parent-demand evidence. The request then described that candidate's target as
unavailable. JEV rejected the frontier; repeated unchanged observations correctly
did not grant a new decision attempt.

PRs #252 and #257 established the direct alternative and current parent binding.
PRs #473 and #499 repaired other candidate objective cases. This fixes their
composition for native-qualified outpost alternatives; it does not lower any
JEV gate or claim an outpost's future payback.

## Repair

Objective binding version 4 introduced verification of the retained parent
document against the typed, same-tick demand proof. Version 6 uses the same
current-parent check for model-facing evidence, the local target and the
progress instructions. It rechecks the retained parent after each candidate
count or byte trim. If the check fails, the request keeps the executable gather
step and its independently observed start facts. The evidence copy omits the
parent-demand witness, dependent target and recipe path, promoted immediate
scope, parent-demand reason and current raw-material bill.

During two-stage choice, a matching assessed parent that JEV rejected can
remain in `local_objective_parent_plans` as demand evidence for the manual
alternative. `candidate_plans` and the choice criteria list only eligible
plans.
The full evidence counts toward the request byte limit. Saved decisions through
binding version 5 reconstruct their original assessment and choice requests
byte for byte.

## Efficient diagnosis and recovery

1. Capture the accepted native observation, planner memory, complete candidate
   evidence, and actual model request. Check both evidence qualification and
   `local_objective`; valid evidence alone does not prove the final packet is
   coherent. Distinguish the first rejected frontier from later fallback batches.
2. Replay the composed planner and request builder offline. The captured fixture
   `native-v39-outpost-objective.json` records the accepted snapshot and relevant
   planner state without provider credentials or gameplay calls.
3. Test both model packets with stale evidence, mismatched parent purpose,
   candidate count and byte limits, and settled checkpoint replay.
4. Deploy using the existing single-owner changed-source handoff. Preserve the
   exact stopped checkpoint, session, failures, attempts, receipts, and native
   ownership. Resume only a settled hold with no unresolved action or job.
5. Confirm a new confident strict JEV choice and fresh native useful progress;
   repin the progress observer while retaining its history-watermark repair.
   Keep the interrupted acceptance window as evidence and start a separately
   identified window for the new controller. Issue #495 remains open until
   an actual 24-hour run meets its acceptance criteria.

Offline tests cover packet contents and checkpoint replay. Production
continuation requires a separate live run to verify model choice and useful
native progress.
