"""Bounded, content-free observation profiling; metrics never authorize actions."""
from __future__ import annotations

import json
import math
import re
import time
from collections import Counter
from copy import deepcopy
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from .iteration_timing import measured, span, native_io, request_size

MAX_PAYLOAD_BYTES = 8 * 1024 * 1024
LABELS = {"fair_state", "player_state", "inventory", "entities", "output_inventory",
          "native_factory", "campaign_snapshot", "discovery", "nearest", "other"}


def label(command: str) -> str:
    # Fixed labels only: never retain Lua, targets, URLs, native errors or secrets.
    for needle, name in (("campaign.observation_snapshot", "campaign_snapshot"),
                         ("campaign.observe()", "campaign_snapshot"),
                         ("discover_mine_target", "discovery"),
                         ("next_mine_target", "discovery"),
                         ("fair.observe", "fair_state"), ("inspect_inventory", "inventory"),
                         ("get_entities", "entities"), ("nearest", "nearest"),
                         ("position={agent.position", "player_state")):
        if needle in command:
            return name
    return "other"


class ObservationProfile:
    """Ordered, nested wall/process-CPU clocks; never a network-time estimator.

    A profile belongs to one sequential observation. Process CPU is for this
    Python process, including other threads, not native Factorio or host CPU.
    Inclusive helper/RPC durations remain for compatibility. Exclusive nested
    intervals partition each observed clock without adding parents to children.
    """
    def __init__(self, clock=time.perf_counter_ns, cpu_clock=time.process_time_ns):
        self.clock, self.cpu_clock = clock, cpu_clock
        self.started, self.cpu_started = clock(), cpu_clock()
        self._last_wall, self._last_cpu = self.started, self.cpu_started
        self._valid = True
        self.calls: dict[str, dict] = {}
        self.native_ns: dict[str, int] = {}
        self.subcalls: dict[str, dict] = {}
        self.decode_ns = 0
        self.cache = Counter()
        self._stack: list[dict] = []
        self._exclusive = Counter()
        self._exclusive_cpu = Counter()

    def _sample(self):
        wall, cpu = self.clock(), self.cpu_clock()
        if wall < self._last_wall or cpu < self._last_cpu:
            self._valid = False
        self._last_wall, self._last_cpu = wall, cpu
        return wall, cpu

    @contextmanager
    def _timed(self, category, name):
        start, cpu_start = self._sample()
        frame = {'children': 0, 'child_cpu': 0, 'failed': False,
                 'response_bytes': 0, 'request_bytes': 0}
        self._stack.append(frame)
        try:
            yield frame
        except BaseException:
            frame['failed'] = True
            raise
        finally:
            end, cpu_end = self._sample()
            elapsed = max(0, end - start)
            cpu = max(0, cpu_end - cpu_start)
            if frame['children'] > elapsed or frame['child_cpu'] > cpu:
                self._valid = False
            self._stack.pop()
            exclusive = max(0, elapsed - frame['children'])
            exclusive_cpu = max(0, cpu - frame['child_cpu'])
            self._exclusive[category] += exclusive
            self._exclusive_cpu[category] += exclusive_cpu
            if self._stack:
                self._stack[-1]['children'] += elapsed
                self._stack[-1]['child_cpu'] += cpu
            if category == 'decode':
                self.decode_ns += elapsed
            else:
                destination = self.calls if category == 'rpc' else self.subcalls
                row = destination.setdefault(name, {
                    'count': 0, 'failed': 0, 'total_ns': 0, 'max_ns': 0,
                    'exclusive_ns': 0, 'process_cpu_ns': 0, 'exclusive_process_cpu_ns': 0})
                for key, value in (('count', 1), ('failed', int(frame['failed'])),
                                   ('total_ns', elapsed), ('exclusive_ns', exclusive),
                                   ('process_cpu_ns', cpu), ('exclusive_process_cpu_ns', exclusive_cpu)):
                    row[key] += value
                row['max_ns'] = max(row['max_ns'], elapsed)
                if category == 'rpc':
                    for key in ('request_bytes', 'response_bytes'):
                        row[key] = row.get(key, 0) + frame[key]

    def rpc(self, name, operation, request_bytes=0):
        name = name if name in LABELS else 'other'
        with self._timed('rpc', name) as frame:
            frame['request_bytes'] = request_bytes
            result = operation()
            values = result.values() if isinstance(result, dict) else [result]
            frame['response_bytes'] = sum(len(v.encode('utf-8')) for v in values if isinstance(v, str))
            return result

    @measured("fle_helper")
    def subcall(self, name, operation):
        name = name if name in LABELS else 'other'
        with self._timed('helpers', name):
            return operation()

    def decode(self, raw, *, strict_snapshot=False):
        if not isinstance(raw, str) or len(raw.encode('utf-8')) > MAX_PAYLOAD_BYTES:
            raise ValueError('Observation payload exceeds the declared budget')
        with self._timed('decode', 'other'), span('native_decode'):
            if not strict_snapshot:
                return json.loads(raw)
            return _decode_snapshot(raw)

    def summary(self):
        end, cpu_end = self._sample()
        total = max(0, end - self.started)
        cpu = max(0, cpu_end - self.cpu_started)
        rpc = sum(row['total_ns'] for row in self.calls.values())
        # Only completed, ordered intervals may be partitioned. A mid-call
        # diagnostic remains explicitly unavailable rather than inventing time.
        complete = not self._stack
        wall = {name: self._exclusive[name] for name in ('rpc', 'helpers', 'decode')}
        cpu_parts = {name: self._exclusive_cpu[name] for name in ('rpc', 'helpers', 'decode')}
        if sum(wall.values()) > total or sum(cpu_parts.values()) > cpu:
            self._valid = False
        complete = complete and self._valid
        wall['unattributed'] = total - sum(wall.values()) if complete else None
        cpu_parts['unattributed'] = cpu - sum(cpu_parts.values()) if complete else None
        legacy_residual = max(0, total - rpc - self.decode_ns)
        return {'schema': 1, 'attribution_schema': 1, 'total_ns': total,
                'process_cpu_ns': cpu, 'wall_clock': 'perf_counter_ns',
                'cpu_clock': 'process_time_ns', 'cpu_scope': 'python_process_including_other_threads',
                'calls': deepcopy(self.calls), 'subcalls': deepcopy(self.subcalls),
                'decode_ns': self.decode_ns, 'native_ns': dict(self.native_ns),
                'decode_scope': 'instrumented_envelopes_only',
                'local_unattributed_ns': legacy_residual,
                'unattributed_wall_ns': wall['unattributed'],
                'legacy_residual_scope': 'wall_minus_inclusive_rpc_and_envelope_decode_not_cpu',
                'wall_partition_ns': wall if complete else None,
                'process_cpu_partition_ns': cpu_parts if complete else None,
                'partition_complete': complete,
                'cache': dict(self.cache), 'durations_are_inclusive': True,
                'native_timing_available': bool(self.native_ns),
                'rpc_includes_native_and_transport': True,
                'transport_separation_available': False,
                'helper_retry_attempts': None, 'helper_backoff_ns': None}


class ProfiledTools:
    """Time opaque FLE helpers even when they retain their own RCON reference."""
    def __init__(self, tools, profile):
        self.tools, self.profile = tools, profile

    def __getattr__(self, name):
        original = getattr(self.tools, name)
        labels = {"inspect_inventory": "inventory", "get_entities": "entities", "nearest": "nearest"}
        if name not in labels or not callable(original):
            return original
        def invoke(*args, **kwargs):
            key = "output_inventory" if name == "inspect_inventory" and (args or kwargs) else labels[name]
            return self.profile.subcall(key, lambda: original(*args, **kwargs))
        return invoke


class ProfiledRcon:
    def __init__(self, client, profile):
        self.client, self.profile = client, profile

    def __getattr__(self, name):
        return getattr(self.client, name)

    def send_command(self, command):
        return native_io("native_command", lambda: self.profile.rpc(
            label(command), lambda: self.client.send_command(command), len(command.encode("utf-8"))),
            request_bytes=request_size(command))

    def send_commands(self, commands):
        # Preserve the delegate's batching and result keys exactly.
        return native_io("native_batch", lambda: self.profile.rpc(
            "other", lambda: self.client.send_commands(commands),
            sum(len(v.encode("utf-8")) for v in commands.values())),
            request_bytes=request_size(commands))


@contextmanager
def profile_backend(backend):
    profile = ObservationProfile()
    instance = backend._instance
    original = instance.rcon_client
    # FLE 0.4.3 tools retain LuaScriptManager as their connection and call
    # manager.rcon_client. Wrap that shared reference too, so helper RPCs are
    # counted inside their inclusive helper interval rather than disappearing.
    manager = getattr(instance, 'lua_script_manager', None)
    shared_manager_client = manager is not None and getattr(manager, 'rcon_client', None) is original
    profiled = ProfiledRcon(original, profile)
    previous_profile = getattr(backend, '_observation_profile', None)
    instance_installed = manager_installed = profile_installed = False
    primary_error = None
    try:
        instance.rcon_client = profiled
        instance_installed = True
        if shared_manager_client:
            manager.rcon_client = profiled
            manager_installed = True
        backend._observation_profile = profile
        profile_installed = True
        yield profile
    except BaseException as error:
        primary_error = error
        raise
    finally:
        cleanup_error = None

        def attempt(operation):
            nonlocal cleanup_error
            try:
                operation()
            except BaseException as error:
                if cleanup_error is None:
                    cleanup_error = error

        if instance_installed:
            attempt(lambda: setattr(instance, 'rcon_client', original))
        if manager_installed:
            attempt(lambda: setattr(manager, 'rcon_client', original))
        if profile_installed:
            attempt(lambda: setattr(backend, '_observation_profile', previous_profile))
            attempt(lambda: setattr(backend, 'last_observation_profile', profile.summary()))
        if primary_error is None and cleanup_error is not None:
            raise cleanup_error


def _unique_members(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate member')
        result[key] = value
    return result


def _decode_snapshot(raw: str):
    # Keep the field context for capacity diagnostics without a second parse.
    invalid = object()
    nonfinite = False

    def number(token):
        nonlocal nonfinite
        value = float(token)
        if math.isfinite(value):
            return value
        nonfinite = True
        return invalid

    try:
        result = json.loads(raw, object_pairs_hook=_unique_members,
                            parse_constant=number, parse_float=number)
    except (ValueError, RecursionError):
        raise ValueError('Invalid native observation JSON') from None
    if not nonfinite:
        return result

    def contains_invalid(value):
        pending = [value]
        while pending:
            item = pending.pop()
            if item is invalid:
                return True
            if isinstance(item, dict):
                pending.extend(item.values())
            elif isinstance(item, list):
                pending.extend(item)
        return False

    if isinstance(result, dict) and result.get('schema') == 2:
        if contains_invalid(result.get('inventory_capacity')):
            raise ValueError('Invalid atomic inventory capacity')
        factory = result.get('factory')
        entities = factory.get('entities') if isinstance(factory, dict) else None
        if isinstance(entities, dict):
            for entity in entities.values():
                if isinstance(entity, dict) and contains_invalid(entity.get('fuel_insertable')):
                    raise ValueError('Invalid atomic capacity')
    raise ValueError('Invalid native observation JSON')


def parse_snapshot(raw: str, profile: ObservationProfile, *, schemas: tuple[int, ...] = (1,)) -> dict:
    try:
        bounded = isinstance(raw, str) and len(raw.encode("utf-8")) <= MAX_PAYLOAD_BYTES
    except UnicodeError:
        bounded = False
    if not bounded:
        raise ValueError("Invalid bounded native observation")
    payloads = []
    stages: dict[str, int | None] = {}
    for line in raw.splitlines():
        if line.startswith("JEV_SNAPSHOT|"):
            payloads.append(line.removeprefix("JEV_SNAPSHOT|"))
        elif line.startswith("JEV_NATIVE_PROFILE|"):
            name = line.removeprefix("JEV_NATIVE_PROFILE|").partition("|")[0]
            if name not in {"campaign_snapshot", "discovery", "serialize"}:
                continue
            if name in stages:
                stages[name] = None
                continue
            stages[name] = None
            match = re.fullmatch(r"JEV_NATIVE_PROFILE\|(campaign_snapshot|discovery|serialize)\|\s*([0-9]+(?:\.[0-9]+)?)\s*(ms|us|s)", line)
            if match:
                name, amount, unit = match.groups()
                value = float(amount) * {"s": 1e9, "ms": 1e6, "us": 1e3}[unit]
                if math.isfinite(value) and 0 <= value <= 1e15:
                    stages[name] = round(value)
            # Unrecognized localized profiler output is unknown, never zero.
    if len(payloads) != 1:
        raise ValueError("Missing or ambiguous native observation envelope")
    result = profile.decode(payloads[0], strict_snapshot=True)
    if not isinstance(result, dict) or type(result.get("schema")) is not int or result["schema"] not in schemas:
        raise ValueError("Unsupported native observation envelope")
    for name, value in stages.items():
        if value is None:
            profile.native_ns.pop(name, None)
        else:
            profile.native_ns[name] = value
    return result


def host_pressure(root: Path = Path("/proc")) -> dict:
    """Read fixed host counters; malformed evidence invalidates the whole sample."""
    result = {"schema": 1, "sampled_monotonic_ns": time.monotonic_ns(), "available": False}
    try:
        memory = {}
        for line in (root / "meminfo").read_text().splitlines():
            if match := re.match(r"\s*(MemAvailable|MemTotal|SwapTotal|SwapFree)\b", line):
                key, separator, value = line.partition(":")
                if not separator or key != match.group(1):
                    raise ValueError("Invalid memory counter name")
                parts = value.split()
                if (key + "_kib" in memory or len(parts) != 2 or parts[1] != "kB"
                        or not re.fullmatch(r"[0-9]+", parts[0])):
                    raise ValueError("Invalid memory counter")
                memory[key + "_kib"] = int(parts[0])
        if not {"MemTotal_kib", "MemAvailable_kib"} <= memory.keys():
            raise ValueError("Missing memory counter")
        for available, total in (("MemAvailable_kib", "MemTotal_kib"),
                                 ("SwapFree_kib", "SwapTotal_kib")):
            if available in memory and total in memory and memory[available] > memory[total]:
                raise ValueError("Impossible memory counter")
        pressure = {}
        for kind in ("cpu", "memory", "io"):
            try:
                content = (root / "pressure" / kind).read_text()
            except FileNotFoundError:
                continue
            rows = {}
            for line in content.splitlines():
                parts = line.split()
                if not parts:
                    continue
                if parts[0] not in {"some", "full"}:
                    raise ValueError("Unknown pressure row")
                if parts[0] in rows:
                    raise ValueError("Duplicate pressure row")
                values = {}
                for part in parts[1:]:
                    key, separator, value = part.partition("=")
                    if not separator or key in values:
                        raise ValueError("Invalid pressure field")
                    values[key] = value
                if set(values) != {"avg10", "avg60", "avg300", "total"}:
                    raise ValueError("Incomplete pressure row")
                row = {}
                for key in ("avg10", "avg60", "avg300"):
                    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", values[key]):
                        raise ValueError("Invalid pressure percentage")
                    percentage = Decimal(values[key])
                    if not 0 <= percentage <= 100:
                        raise ValueError("Pressure percentage out of range")
                    row[key] = float(percentage)
                if not re.fullmatch(r"[0-9]+", values["total"]):
                    raise ValueError("Invalid pressure total")
                row["total"] = int(values["total"])
                rows[parts[0]] = row
            if not rows:
                raise ValueError("Missing pressure row")
            pressure[kind] = rows
        result.update(available=True, memory=memory, pressure=pressure)
    except (OSError, ValueError, OverflowError):
        result["reason"] = "host_counters_unavailable"
    return result
