# Issue #93 paired composed-planner fixture

Run from a clean checkout with the test dependencies installed:

```sh
PYTHONPATH=src:tests python benchmarks/benchmark_composed_planning.py --paired --samples 100 > planning-pair.json
```

Both arms use the same input/output route controller and corrected demand-aware
scheduler. `current` compiles ordinary capability-composed candidates once;
`redundant_control` discards one extra ordinary compilation before compiling those
candidates again. Both arms then apply the same final capital frontier. This
reconstructs the removed redundant work, not an unmodified historical revision
with different fuel-first scheduling.

The fixtures cover ready logistic science delivery, ready logistic science
crafting, and active research with a supplied science assembler. In the last
fixture the ordinary compiler produces a research wait, and capital planning
adds a gear-production kit offer ahead of it. The wait has a seeded failure
budget of two: it is generated but rejected before selection. The report records
the ordered post-capability plan IDs and bodies, the blocker, and the ordered
post-capability failure-budget rejection rows. Every pair must match on all of
these, and every measured pair must match the first. The benchmark also checks
that each workload actually produces its intended action and that the capital
fixture rejects the wait while keeping the kit offer eligible. These checks run
outside the timed regions; the rejection rows are not an inventory of all
internal planner filters.

Each pair alternates arm order, after one unmeasured warm-up per arm. Outside
both timers, the benchmark checks the snapshot and controller memory against a
common baseline before and after every arm, including warm-ups. This catches
research, commitment, or failure-budget drift even if the plans are unchanged.
The compiler's scratch copy of the failure budgets is regenerated on each call.
The JSON records process CPU and wall-clock nanoseconds; planner constructor counts;
`expansion_visits` (calls to `FactoryPlanner._visit`); `material_expansions`
(calls to `Catalog.material_demands`); and `candidate_compilations` (calls to the
underlying full compiler, including the control's discarded compilation). The
current-source mode also reports `candidate_compilations`. All distributions
exclude warmups.
It reports median and nearest-rank p95 per arm, and paired
control-minus-current deltas. It fingerprints the package/test Python tree,
benchmark file, and pyproject before planner imports and checks for changes
after sampling. Use the recorded interpreter, platform and logical CPU count
when comparing runs. Process clocks can be coarse on some hosts; small timing
differences are descriptive, not a test threshold.

These deterministic fixtures cannot establish native Factorio planning latency
or useful gameplay throughput. Issue #93 requires separately reviewed native
measurements on the deployed exact source, with capacity and PR #91 deployment
conditions recorded in the staged acceptance issue.
