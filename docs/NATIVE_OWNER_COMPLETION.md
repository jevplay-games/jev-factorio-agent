# Native owner completion preflight

The existing native owner's `continuous_owner_v36.py` completed branch at lines
129–142 is the handoff point. Immediately before its existing completion report,
including when a retained checkpoint is resumed and already says completed,
the owner must pass the **same raw checkpoint bytes used for that decision**:

```python
from jev_factorio.native_owner_completion import CompletionRefused, check_completion

# Inside the existing completed branch, immediately before reporting completion:
try:
    check_completion(checkpoint_path, checkpoint_bytes, expected_session, expected_target)
except CompletionRefused:
    return  # stop without reporting completion, launching, retrying or writing state
# Existing completion report follows here.
```

The names are placeholders for the actual owner's retained path, captured bytes,
and independently established session and target; use its existing stop/error
return convention. Capture bytes once for the owner's status decision and this
call, never reserialize the parsed checkpoint. Keep the original source,
attachment, single-writer lock, identity and cutoff checks in force. Hold the
lock through validation and the report: the read-only preflight checks the file
before and after validation but cannot prevent changes by an uncooperative
writer. It authenticates archive evidence relative to the real checkpoint path
and refuses unfinished inner or outer work. Reconciliation must clear any
retained `async_decision` pointer before completion, even if the recorded
disposition is terminal. Coal and solid funding and capital investments must
be released or reconciled, and successor projects must be qualified;
qualified project receipts may remain. The preflight does not authorize a child, a
retry, or a state change.

The private wrapper and its generator are absent here. This is a handoff, not an
integration or proof of the owner's actual public main or retained-resume path.
The runtime owner must integrate and review the call and generator, validate the
actual native path under existing authority, and arrange governed deployment.
Live validation, independent review, publication and deployment remain open.
