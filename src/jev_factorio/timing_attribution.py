"""Small content-free clock samples used by optional latency diagnostics."""
from __future__ import annotations

import threading
import time


class _ThreadLifetime:
    """Identity token that remains stable when a sample is deep-copied."""

    def __deepcopy__(self, memo):
        return self


_thread_state = threading.local()


def sample_clocks(*, wall_clock=None, process_clock=None, thread_clock=None) -> dict:
    """Read monotonic wall and Python CPU clocks without propagating failures."""
    clocks = ((time.perf_counter_ns if wall_clock is None else wall_clock),
              (time.process_time_ns if process_clock is None else process_clock),
              (thread_clock if thread_clock is not None else getattr(time, 'thread_time_ns', None)))
    values = {}
    for key, clock in zip(('wall_ns', 'process_cpu_ns', 'thread_cpu_ns'), clocks):
        try:
            value = clock() if callable(clock) else None
        except Exception:
            value = None
        values[key] = value if type(value) is int and value >= 0 else None
    values['_thread_id'] = threading.get_ident()
    if not hasattr(_thread_state, 'lifetime'):
        _thread_state.lifetime = _ThreadLifetime()
    values['_thread_lifetime'] = _thread_state.lifetime
    return values


def elapsed_clocks(start: dict | None, end: dict, scope: str) -> dict:
    """Return measured deltas; unavailable/regressed clocks stay null."""
    def delta(key):
        before = start.get(key) if isinstance(start, dict) else None
        after = end.get(key) if isinstance(end, dict) else None
        if (type(before) is int and type(after) is int
                and 0 <= before <= after):
            return after - before
        return None

    wall = delta('wall_ns')
    process = delta('process_cpu_ns')
    start_thread = start.get('_thread_id') if isinstance(start, dict) else None
    end_thread = end.get('_thread_id') if isinstance(end, dict) else None
    same_thread = (type(start_thread) is int and type(end_thread) is int
                   and start_thread == end_thread)
    if isinstance(start, dict) and isinstance(end, dict):
        if '_thread_lifetime' in start or '_thread_lifetime' in end:
            lifetime = start.get('_thread_lifetime')
            same_thread = (same_thread and isinstance(lifetime, _ThreadLifetime)
                           and lifetime is end.get('_thread_lifetime'))
    thread = delta('thread_cpu_ns') if same_thread else None
    return {
        'schema': 1,
        'complete': wall is not None and process is not None,
        'clocks': {'wall': 'perf_counter_ns', 'process_cpu': 'process_time_ns',
                   'thread_cpu': 'thread_time_ns' if thread is not None else None},
        'wall_ns': wall,
        'process_cpu_ns': process,
        'thread_cpu_ns': thread,
        'scope': scope,
        'cpu_scope': 'process_cpu_includes_other_python_threads; thread_cpu_is_current_thread',
    }
