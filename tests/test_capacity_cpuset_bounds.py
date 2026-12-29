"""Bounded CPU-set parsing with union semantics and small operation counts."""

import pytest

from jev_factorio import capacity_audit as audit
from jev_factorio.capacity_audit import MAX_CPU, parse_cpu_set


def test_overlapping_and_repeated_ranges_expand_only_the_union(monkeypatch):
    original_expand = audit._expand_cpu_ranges
    expanded = []

    def counted_expand(intervals):
        expanded.extend(last - first + 1 for first, last in intervals)
        return original_expand(intervals)

    monkeypatch.setattr(audit, '_expand_cpu_ranges', counted_expand)
    cpus = parse_cpu_set('4-12,8-20,0-5,4-12,30-32,21-24')

    assert cpus == set(range(25)) | {30, 31, 32}
    # The first four entries and 21-24 merge into one interval; the last is
    # disjoint. Expansion work is 25 + 3 unique IDs, not repeated range sizes.
    assert expanded == [25, 3]


@pytest.mark.parametrize('text', [
    '4-2', '-1', '1,,2', '1 - 2', '1,', '999999999', '1-999999999',
    f'{MAX_CPU + 1}', f'0-{MAX_CPU + 1}',
])
def test_invalid_cpu_set_syntax_range_and_id_are_rejected(text):
    with pytest.raises(ValueError):
        parse_cpu_set(text)


def test_highest_supported_cpu_id_is_accepted():
    assert parse_cpu_set(str(MAX_CPU)) == {MAX_CPU}
