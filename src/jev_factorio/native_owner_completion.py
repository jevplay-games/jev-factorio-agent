"""Read-only completion preflight for an existing native owner."""
from __future__ import annotations

from pathlib import Path
import math

from . import coal_supply, input_routes, mining_outposts, output_buffers, solid_routes, successors
from .acceptance_io import load_json
from .connector_checkpoint import route_paid_coverage
from .memory import CampaignMemory, load_checkpoint_bytes
from .planning.goals import GOALS, goal_order
from .state import GameSnapshot
from .supervisor import Supervisor


class CompletionRefused(RuntimeError):
    """Completion is not established; the owner must stop and reconcile."""


def _check_layout_unit(layout: str, kind: str, source_unit: int) -> None:
    # Joint and older layouts all start with the kind and furnace unit.
    if layout.split(':', 2)[:2] != [kind, str(source_unit)]:
        raise CompletionRefused(f"Retained {kind} layout belongs to another furnace")


def _check_input(source: str, unit: int, layout: str, parts: dict,
                 memory: CampaignMemory, observation: GameSnapshot | None) -> None:
    _check_layout_unit(layout, 'input', unit)
    expected = input_routes.layout_parts(layout, unit)
    if expected is None:
        if (observation is None or observation.world_kind != 'fle'
                or observation.session_id != memory.session_id
                or type(observation.tick) is not int or observation.tick < memory.last_tick):
            raise CompletionRefused("Legacy input layout requires a current native observation")
        row = input_routes.sources(observation).get(source)
        if (not row or row['source_unit'] != unit or row['layout'] != layout
                or row['state'] != 'ready' or row['parts'] != parts
                or not input_routes.current(row, observation)):
            raise CompletionRefused("Legacy input layout or receipts differ from native evidence")
        expected = [step['part'] for step in row['steps']]
    if parts.keys() != set(expected):
        raise CompletionRefused("Input receipts do not cover the planned layout")


def _bounds_overlap(first, second) -> bool:
    (left, top), (right, bottom) = first
    (other_left, other_top), (other_right, other_bottom) = second
    return left < other_right and other_left < right and top < other_bottom and other_top < bottom


def _check_solid_footprints(endpoints, occupied) -> None:
    checked = []
    for endpoint in endpoints:
        unit = endpoint['unit_number']
        bounds = endpoint['bounds']
        footprint = (solid_routes.point(bounds['left_top']), solid_routes.point(bounds['right_bottom']))
        for other_unit, other_footprint in checked:
            if unit != other_unit and _bounds_overlap(footprint, other_footprint):
                raise CompletionRefused("Distinct solid route endpoints overlap")
        # The retained world is already bound. A chest may be both a paid
        # component and an endpoint, with its identity and position checked above.
        for (_, x, y), occupant in occupied.items():
            tile = ((x - .5, y - .5), (x + .5, y + .5))
            if occupant != unit and _bounds_overlap(footprint, tile):
                raise CompletionRefused("Paid construction overlaps a solid route endpoint")
        checked.append((unit, footprint))


def _check_route_identities(memory: CampaignMemory, observation: GameSnapshot | None) -> None:
    """Allow shared references only when they identify the same entity."""
    units: dict[str, int] = {}
    roles: dict[int, str] = {}
    names: dict[int, str] = {}
    positions: dict[int, tuple[float, float]] = {}

    def bind(role: str, unit: int, name: str | None = None, position: dict | None = None) -> None:
        if units.setdefault(role, unit) != unit or roles.setdefault(unit, role) != role:
            raise CompletionRefused("Retained routes disagree on an entity's role or unit")
        if name is not None and names.setdefault(unit, name) != name:
            raise CompletionRefused("Retained routes disagree on an entity's type")
        if position is not None:
            point = (position['x'], position['y'])
            if positions.setdefault(unit, point) != point:
                raise CompletionRefused("Retained routes disagree on an entity's position")

    def bind_parts(parts: dict, kind: str, source_unit: int) -> None:
        part_names = input_routes.PARTS if kind == 'input' else output_buffers.PARTS
        output_prefix = {'chest': 'output-chest', 'inserter': 'output-arm'}
        for key, part in parts.items():
            role = (f'input:{source_unit}:{key}' if kind == 'input'
                    else f'{output_prefix[key]}:{source_unit}')
            if part['role'] != role:
                raise CompletionRefused(f"Retained {kind} {key} role does not match its furnace and part")
            bind(role, part['unit_number'], part_names[key])

    # Input and output receipts omit the step list, including successor mirrors.
    for kind in ('input', 'output'):
        for source, route in getattr(memory, kind + '_commitments', {}).items():
            unit = route['source_unit']
            _check_layout_unit(route['layout'], kind, unit)
            bind(source, unit, 'stone-furnace')
            bind_parts(route['parts'], kind, unit)
    for source, project in getattr(memory, 'successor_projects', {}).items():
        unit = project['source_unit']
        bind(source, unit, 'stone-furnace')
        bind('recipe:' + source.removeprefix('growth:'), project['predecessor_unit'], 'stone-furnace')
        receipt = memory.successor_receipts[source]
        for kind in ('input', 'output'):
            bind_parts(receipt[kind], kind, unit)

    occupied = {}

    def occupy(surface, unit, name, point):
        offsets = ((-1, 0, 1) if name == 'electric-mining-drill'
                   else (-.5, .5) if name in ('burner-mining-drill', 'stone-furnace') else (0,))
        for dx in offsets:
            for dy in offsets:
                tile = (surface, point['x'] + dx, point['y'] + dy)
                if occupied.setdefault(tile, unit) != unit:
                    raise CompletionRefused("Paid construction overlaps another entity")

    input_owners = dict(getattr(memory, 'input_commitments', {}))
    output_owners = dict(getattr(memory, 'output_commitments', {}))
    for source, project in getattr(memory, 'successor_projects', {}).items():
        receipt = memory.successor_receipts[source]
        input_owners[source] = {'source_unit': project['source_unit'],
                                'layout': receipt['input_layout'], 'parts': receipt['input']}
        output_owners[source] = {'source_unit': project['source_unit'],
                                 'layout': receipt['output_layout'], 'parts': receipt['output']}
    observed_world = None
    if input_owners or output_owners:
        if (observation is None or observation.world_kind != 'fle'
                or observation.session_id != memory.session_id
                or type(observation.tick) is not int or observation.tick < memory.last_tick):
            raise CompletionRefused("Paid input and output geometry requires a current native observation")
        runtime = observation.factory.get('acceptance_runtime', {})
        if (runtime.get('session_id') != memory.session_id
                or any(type(runtime.get(k)) is not int or runtime[k] <= 0
                       for k in ('surface_index', 'force_index', 'actor_unit'))):
            raise CompletionRefused("Observed construction world is not bound")
        observed_world = (runtime['surface_index'], runtime['force_index'])
        entities = observation.factory.get('entities', {})
        for kind, owners, module in (('input', input_owners, input_routes),
                                     ('output', output_owners, output_buffers)):
            if not owners:
                continue
            rows = module.sources(observation)
            for source, saved in owners.items():
                row = rows.get(source, {})
                source_entity = entities.get(source, {})
                furnace_point = source_entity.get('position')
                if (source_entity.get('name') != 'stone-furnace'
                        or type(source_entity.get('unit_number')) is not int
                        or source_entity['unit_number'] != saved['source_unit']
                        or not isinstance(furnace_point, dict) or set(furnace_point) != {'x', 'y'}
                        or any(type(v) not in (int, float) or not math.isfinite(v)
                               or abs(v) > 1_000_000 or v % 1 != 0
                               for v in furnace_point.values())
                        or row.get('source_unit') != saved['source_unit']
                        or row.get('layout') != saved['layout']
                        or row.get('parts') != saved['parts']
                        or row.get('state') != 'ready' or row.get('topology') is not True
                        or not module.current(row, observation)):
                    raise CompletionRefused("Observed route differs from retained ownership")
                bind(source, saved['source_unit'], 'stone-furnace', furnace_point)
                occupy(runtime['surface_index'], saved['source_unit'], 'stone-furnace', furnace_point)
                for key, part in saved['parts'].items():
                    entity = entities.get(part['role'], {})
                    point = entity.get('position')
                    name = module.PARTS[key]
                    if (type(entity.get('unit_number')) is not int
                            or entity['unit_number'] != part['unit_number'] or entity.get('name') != name
                            or not isinstance(point, dict) or set(point) != {'x', 'y'}
                            or any(type(v) not in (int, float) or not math.isfinite(v)
                                   or abs(v) > 1_000_000 for v in point.values())
                            or any(v % 1 != (0 if name == 'burner-mining-drill' else .5)
                                   for v in point.values())):
                        raise CompletionRefused("Observed paid component geometry is invalid")
                    bind(part['role'], part['unit_number'], name, point)
                    occupy(runtime['surface_index'], part['unit_number'], name, point)
    epoch = getattr(memory, 'solid_epoch', {})
    for field in ('coal_commitments', 'outpost_commitments', 'solid_commitments'):
        for saved in getattr(memory, field, {}).values():
            surface = (saved['surface_index'] if field == 'outpost_commitments'
                       else epoch['surface_index'])
            for step in saved['steps']:
                if step['part'] not in saved['parts']:
                    continue
                part = saved['parts'][step['part']]
                unit = part['unit_number']
                point = step['position']
                bind(part['role'], unit, step['name'], point)
                occupy(surface, unit, step['name'], point)
    # Each coal source already matches a solid corridor with the same target.
    endpoints = []
    for route in getattr(memory, 'solid_commitments', {}).values():
        for endpoint in (route['source'], route['target']):
            endpoints.append(endpoint)
            bind(endpoint['role'], endpoint['unit_number'], endpoint['name'], endpoint['position'])

    outposts = getattr(memory, 'outpost_commitments', {})
    routes = memory.connector_ownership['routes'] if memory.connector_ownership is not None else {}
    worlds = {(row['surface_index'], row['force_index'])
              for row in (*outposts.values(), *routes.values())}
    if observed_world:
        worlds.add(observed_world)
    if epoch:
        worlds.add((epoch['surface_index'], epoch['force_index']))
    if len(worlds) > 1:
        raise CompletionRefused("Retained routes disagree on surface or force")
    _check_solid_footprints(endpoints, occupied)

    if observed_world and runtime['actor_unit'] in roles:
        raise CompletionRefused("Character unit reuses a retained route unit")

    if routes:
        actor = next(iter(routes.values()))['actor_unit']
        if observed_world and runtime['actor_unit'] != actor:
            raise CompletionRefused("Observed construction actor differs from connector actor")
        for route in routes.values():
            if route['actor_unit'] != actor:
                raise CompletionRefused("Connector routes disagree on actor")
            if route['source'] == route['target']:
                raise CompletionRefused("Connector endpoints must be distinct")
            for side in ('source', 'target'):
                bind(route[side], route[side + '_unit'])
        if actor in roles:
            raise CompletionRefused("Character unit reuses a retained route unit")
        _check_connector_cells(routes, set(roles) | {actor}, occupied, endpoints)


def _check_connector_cells(routes, endpoint_and_part_units, occupied, endpoints) -> None:
    locations = {}
    occupants = {}
    for receipt, route in routes.items():
        if not route_paid_coverage(routes, receipt):
            raise CompletionRefused("Connector route is unfinished or lacks payment evidence")
        for cell in route['cells']:
            unit = cell['unit_number']
            if unit in endpoint_and_part_units:
                raise CompletionRefused("A connector cell reuses a retained route unit")
            position = cell['position']
            location = (route['surface_index'], position['x'], position['y'])
            # All retained routes have already been matched to one surface.
            if any(solid_routes._inside(location[1:], endpoint) for endpoint in endpoints):
                raise CompletionRefused("Connector cell overlaps a solid route endpoint")
            if location in occupied:
                raise CompletionRefused("Connector cell overlaps paid construction")
            identity = (unit, route['kind'])
            if (locations.setdefault(unit, location) != location
                    or occupants.setdefault(location, identity) != identity):
                raise CompletionRefused("Connector routes disagree on a shared cell")


def _check_construction(memory: CampaignMemory, input_observation: GameSnapshot | None) -> None:
    # Funding ends at the first paid component, even between one-step plans.
    solid = getattr(memory, 'solid_commitments', {})
    if any(solid_routes.remaining(saved) for saved in solid.values()):
        raise CompletionRefused("Solid route construction remains unfinished")
    coal = getattr(memory, 'coal_commitments', {})
    targets = getattr(memory, 'coal_targets', ())
    for route_id, route in solid.items():
        source_endpoint, target_endpoint = route['source'], route['target']
        expected_id = (f"solid:{source_endpoint['unit_number']}:{target_endpoint['unit_number']}:"
                       f"{route['item']}:{target_endpoint['inventory']}")
        if route_id != expected_id or any(
                paid['role'] != f'{expected_id}:{part}' for part, paid in route['parts'].items()):
            raise CompletionRefused("Solid corridor ID or paid role does not match its endpoints and parts")
        target = target_endpoint['role']
        if (target in targets and source_endpoint['role'] == coal_supply.role(target, 'chest')
                and target not in coal):
            raise CompletionRefused("Coal corridor lacks its source bundle")
    for saved in coal.values():
        if (saved['parts'].keys() != coal_supply.PARTS.keys()
                or coal_supply.matching_corridor(saved, solid) is None):
            raise CompletionRefused("Coal source or corridor construction remains unfinished")
    if any(mining_outposts.remaining_kit(saved) for saved in
           getattr(memory, 'outpost_commitments', {}).values()):
        raise CompletionRefused("Mining outpost construction remains unfinished")
    # The typed loader validates successor output ownership only when the
    # output-buffer extension is present, even for an empty ordinary owner map.
    if hasattr(memory, 'successor_schema') and not hasattr(memory, 'output_buffers_schema'):
        raise CompletionRefused("Successor checkpoint lacks output-buffer ownership")
    projects = getattr(memory, 'successor_projects', {})
    inputs = getattr(memory, 'input_commitments', {})
    outputs = getattr(memory, 'output_commitments', {})
    if any(saved['parts'].keys() != output_buffers.PARTS.keys() for saved in outputs.values()):
        raise CompletionRefused("Output buffer construction remains unfinished")
    for source, saved in inputs.items():
        _check_input(source, saved['source_unit'], saved['layout'], saved['parts'], memory, input_observation)
        if source in successors.ROLES:
            if source not in projects:
                raise CompletionRefused("Growth input lacks a successor project")
        else:
            output = outputs.get(source)
            if output is None or output['source_unit'] != saved['source_unit']:
                raise CompletionRefused("Ordinary input lacks an output buffer for the same furnace")
    # Work backwards so both the production window and craft completion
    # are bounded by the next project's start, or by the capture for the last.
    proof_cutoff = memory.last_tick
    for source in sorted(projects, key=lambda role: projects[role]['started_tick'], reverse=True):
        project = projects[source]
        receipt = memory.successor_receipts.get(source)
        if (project['status'] != 'qualified' or not receipt
                or not project['source_unit']
                or not receipt['input_layout']
                or receipt['output'].keys() != output_buffers.PARTS.keys()):
            raise CompletionRefused("Successor project remains unresolved")
        _check_input(source, project['source_unit'], receipt['input_layout'], receipt['input'],
                     memory, input_observation)
        _check_layout_unit(receipt['output_layout'], 'output', project['source_unit'])
        if source in inputs and inputs[source] != {
            'source_unit': project['source_unit'], 'layout': receipt['input_layout'],
            'parts': receipt['input'],
        }:
            raise CompletionRefused("Growth input differs from successor receipts")
        successors.validate_proofs(
            receipt['use'], receipt['qualification'], role=source, source_unit=project['source_unit'],
            started_tick=project['started_tick'], tick=proof_cutoff, required=True,
        )
        if receipt['use']['input_layout'] != receipt['input_layout']:
            raise CompletionRefused("Successor proof belongs to another input route")
        proof_cutoff = project['started_tick']
    _check_route_identities(memory, input_observation)


def check_completion(checkpoint_path: Path, decision_bytes: bytes,
                     session_id: str, target: str, *, input_observation: GameSnapshot | None = None) -> None:
    """Admit only the unchanged, typed, completed capture with no durable work.

    The caller must retain its writer lock and other source, attachment and
    cutoff checks throughout the decision and reporting boundary. Input and output
    receipts require an independent observation from that verified native world.
    """
    memory = None
    try:
        path = Path(checkpoint_path)
        if not isinstance(decision_bytes, bytes) or path.read_bytes() != decision_bytes:
            raise CompletionRefused("Checkpoint changed or is unavailable")
        # Reject duplicate keys at every depth before the typed loader selects
        # checkpoint extensions or follows archive pointers.
        checkpoint = load_json(decision_bytes)
        memory = load_checkpoint_bytes(decision_bytes, session_id, target,
                                       checkpoint_path=path)
        if memory.status != "completed":
            raise CompletionRefused("Checkpoint is not completed")
        order = goal_order(memory.target)
        ticks = memory.completed_goals
        if any(goal not in ticks for goal in order):
            raise CompletionRefused("Checkpoint lacks the target milestone or a prerequisite")
        if any(ticks[parent] > ticks[goal] for goal in order for parent in GOALS[goal].prerequisites):
            raise CompletionRefused("Checkpoint records a milestone before its prerequisite")
        # Even a terminal disposition can precede provider acknowledgment.
        if memory.async_decision is not None:
            raise CompletionRefused("Async decision still requires reconciliation")
        if any(getattr(memory, field, None) is not None for field in
               ("coal_funding", "solid_funding", "capital_investment")):
            raise CompletionRefused("Project funding or investment remains live")
        _check_construction(memory, input_observation)
        if Supervisor.has_unresolved_work(checkpoint, path):
            raise CompletionRefused("Checkpoint has unresolved work")
        if path.read_bytes() != decision_bytes:
            raise CompletionRefused("Checkpoint changed during validation")
    except CompletionRefused:
        raise
    except Exception as error:
        raise CompletionRefused("Checkpoint or its evidence is invalid or unavailable") from error
    finally:
        index = getattr(memory, "_blocked_recovery_archive_index", None)
        if index is not None:
            try:
                index.close()
            except Exception as error:
                raise CompletionRefused("Archive index could not be closed") from error
