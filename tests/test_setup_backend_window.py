import pytest

from jev_factorio.setup_timing import BACKEND_STAGES, STAGES, SetupTiming


def collect(events):
    values = iter((wall, cpu) for _, _, wall, cpu in events)
    current = None

    def wall():
        nonlocal current
        current = next(values)
        return current[0]

    timing = SetupTiming(None, backend_expected=True, wall_clock=wall,
                         cpu_clock=lambda: current[1], thread_clock=lambda: 0)
    for kind, stage, _, _ in events:
        getattr(timing, kind)(stage)
    return timing


def sequence():
    events = []
    for stage in STAGES:
        events.append(('mark', stage))
        if stage == 'dashboard_ready':
            events.extend(('mark_backend', detail) for detail in BACKEND_STAGES)
    return [(kind, stage, i * 10, i * 10) for i, (kind, stage) in enumerate(events)]


def statuses(timing):
    return timing.result()['status'], timing.profile_result()['status']


def test_valid_nested_and_equal_timestamps():
    events = sequence()
    assert statuses(collect(events)) == ('complete', 'complete')
    assert statuses(collect([(k, s, 10, 10) for k, s, _, _ in events])) == ('complete', 'complete')


@pytest.mark.parametrize('position', [0, 1, 2, 3, 5, 6, 7, 8])
def test_backend_sequence_outside_dashboard_window_is_partial(position):
    events = sequence()
    backend = [event for event in events if event[0] == 'mark_backend']
    outer = [event for event in events if event[0] == 'mark']
    events = outer[:position] + backend + outer[position:]
    events = [(k, s, i * 10, i * 10) for i, (k, s, _, _) in enumerate(events)]
    assert statuses(collect(events)) == ('partial', 'partial')


def test_early_attach_and_late_fair_are_partial():
    events = sequence()
    attach = events.pop(4)
    events.insert(3, attach)
    events = [(k, s, i * 10, i * 10) for i, (k, s, _, _) in enumerate(events)]
    assert statuses(collect(events)) == ('partial', 'partial')
    events = sequence()
    fair = events.pop(7)
    events.insert(8, fair)
    events = [(k, s, i * 10, i * 10) for i, (k, s, _, _) in enumerate(events)]
    assert statuses(collect(events)) == ('partial', 'partial')


@pytest.mark.parametrize('index,clock', [(4, 2), (4, 3), (8, 2), (8, 3)])
def test_cross_boundary_regression_is_not_hidden_by_short_backend(index, clock):
    events = sequence()
    event = list(events[index])
    event[clock] = events[index - 1][clock] - 1
    events[index] = tuple(event)
    timing = collect(events)
    assert statuses(timing) == ('partial', 'partial')
    assert timing.result()['phases']
    assert timing.profile_result()['phases']


def test_mock_without_backend_cuts_is_complete():
    timing = SetupTiming(None, wall_clock=lambda: 1, cpu_clock=lambda: 1,
                         thread_clock=lambda: 1)
    for stage in STAGES:
        timing.mark(stage)
    assert statuses(timing) == ('complete', 'complete')
    assert timing.result()['backend_phases'] == []
