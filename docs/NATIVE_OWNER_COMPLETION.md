# Native owner completion preflight

The existing native owner's `continuous_owner_v36.py` completed branch at lines
129–142 is the handoff point. Immediately before its existing completion report,
including when a retained checkpoint is resumed and already says completed,
the owner must pass the **same raw checkpoint bytes used for that decision**:

```python
from jev_factorio.native_owner_completion import CompletionRefused, check_completion

# Inside the existing completed branch, immediately before reporting completion:
try:
    check_completion(checkpoint_path, checkpoint_bytes, expected_session, expected_target,
                     input_observation=native_observation)
except CompletionRefused:
    return  # stop without reporting completion, launching, retrying or writing state
# Existing completion report follows here.
```

The names are placeholders for the actual owner's retained path, captured bytes,
and independently established session and target; use its existing stop/error
return convention. Capture bytes once for the owner's status decision and this
call. Never reserialize the parsed checkpoint. The preflight rejects duplicate
JSON keys at every level before loading the checkpoint. Keep the original source,
attachment, single-writer lock, identity and cutoff checks in force. Hold the
lock through validation and the report: the read-only preflight checks the file
before and after validation but cannot prevent changes by an uncooperative
writer. It authenticates archive evidence relative to the real checkpoint path
and refuses unfinished inner or outer work. The checkpoint must record
completion of the expected target and all of its prerequisites. Each dependent
milestone must be recorded at or after its prerequisites. Milestones verified
in the same observation can share a tick.
Reconciliation must clear any retained `async_decision` pointer before
completion, even if the recorded disposition is terminal. Coal and solid funding and capital investments must
be released or reconciled. Funding can clear after the first paid component.

The preflight checks solid routes, coal sources, mining outposts, input routes
and output buffers for missing parts. Each retained role must identify one
distinct unit across furnaces, paid parts and route endpoints. Solid endpoint
footprints must be clear of other endpoints and paid construction. A corridor
can draw from a paid wooden chest when the endpoint agrees on role, unit,
entity type and position. Fuel corridors may serve steel furnaces. A fuel
target that also serves as an input or output producer, successor or predecessor
must be a stone furnace. Input and output layouts must identify the furnace
recorded in the commitment or successor project. Newly planned native input
layouts carry the belt count from the original steps. The preflight requires
every planned belt, the inserter and the drill for both ordinary and successor
routes. For all retained input and output receipts, pass `input_observation=` with an independently
obtained `GameSnapshot` from the verified native attachment under the existing
lock and cutoff checks. Its session must match and its tick must be at or after
the checkpoint tick. Its ready input and output layouts, furnaces, paid receipts, entity identities and positions must agree with the checkpoint. Its `acceptance_runtime` must identify the session, actor, surface and force; these must match retained connector and world evidence. The observed geometry includes the full mining drill footprint and is checked against all other paid construction, solid endpoints and connector cells. Stop without reporting completion
if that evidence is unavailable. An ordinary input route
requires both paid output-buffer components for the same source and
furnace unit. Growth routes use their successor receipts for output
ownership. Each input or output component role must name its furnace
and component. Solid corridor IDs and paid component roles must agree
with their endpoints, item, destination and component.

Each connector must have distinct endpoints and be complete with no pending
cell. The preflight checks every receipt with `route_paid_coverage`. Each
route must pay for its own pipes. Only electricity routes may reuse an
external small electric pole. For each such pole, exactly one other completed
electricity route must record payment for the same pole unit at the same
position. Both routes must share the same source role and unit, actor,
surface, force and session. An external reference alone cannot establish
payment. Connector cells must have units distinct from endpoints and paid
route parts. Connector cells must also lie outside paid construction and the
saved bounds of every solid route source and target.

All retained mining outposts and connectors must agree on surface and force
with each other and with any bound solid epoch. This check also applies to
outposts when there are no connectors.

Each coal source must have exactly one corridor matching its paid wooden
chest, including the chest inventory and empty recipe, as well as its
destination, item and planned steps. In a coal treatment, each retained
dedicated corridor also requires its complete source bundle.

Successor checkpoints require the output-buffer extension even when there
are no ordinary output buffers. Projects must be qualified with complete
input and output receipts. The predecessor must match any retained route
for the corresponding recipe role, such as `recipe:iron-plate` for
`growth:iron-plate`. Any retained growth input must match its project's source
unit, layout and paid parts. The preflight checks the craft job's exact recipe yield. Only
plates consumed directly by the recipe count toward the claim, up to the
batch debit and the 200-plate trial limit. The preflight compares the
production window with the project start, craft completion and checkpoint
ticks. Both the qualification window and the craft must finish by the start
of the next project. The preflight applies the same sampling and progress
bounds as live observations. Fully built ownership receipts may remain.
These checks establish construction from saved parts and cannot verify live
material flow. The preflight does not authorize a child, a retry, or a state
change.

The private wrapper and its generator are absent here. This is a handoff, not an
integration or proof of the owner's actual public main or retained-resume path.
The runtime owner must integrate and review the call and generator, validate the
actual native path under existing authority, and arrange governed deployment.
Live validation, independent review, publication and deployment remain open.
