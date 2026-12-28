"""Read-only completion preflight for an existing native owner."""
from __future__ import annotations

from pathlib import Path

from . import coal_supply, input_routes, mining_outposts, output_buffers, solid_routes, successors
from .acceptance_io import load_json
from .memory import CampaignMemory, load_checkpoint_bytes
from .supervisor import Supervisor


class CompletionRefused(RuntimeError):
    """Completion is not established; the owner must stop and reconcile."""


def _input_built(parts: dict) -> bool:
    # Input commitments omit the step list. Construction proceeds from the
    # inserter through descending belt numbers and pays the drill last.
    belts = len(parts) - 2
    return (1 <= belts <= input_routes.MAX_BELTS
            and parts.keys() == {'inserter', 'drill', *(f'belt:{i}' for i in range(1, belts + 1))})


def _check_furnace_identities(memory: CampaignMemory) -> None:
    """Reconcile furnace references across owners before checking their parts."""
    furnaces: dict[str, int] = {}
    components = []

    def bind(role: str, unit: int) -> None:
        if furnaces.setdefault(role, unit) != unit:
            raise CompletionRefused("Retained routes disagree on the furnace for a role")

    for field in ('input_commitments', 'output_commitments'):
        for source, route in getattr(memory, field, {}).items():
            bind(source, route['source_unit'])
            components.extend(route['parts'].values())
    for source, project in getattr(memory, 'successor_projects', {}).items():
        bind(source, project['source_unit'])
        bind('recipe:' + source.removeprefix('growth:'), project['predecessor_unit'])
        receipt = memory.successor_receipts[source]
        components.extend(receipt['input'].values())
        components.extend(receipt['output'].values())

    # Input, output and successor owners all require stone furnaces. A fuel
    # corridor alone can also serve a steel furnace.
    stone_roles = set(furnaces)
    # Each coal source already matches a solid corridor with the same target.
    for route in getattr(memory, 'solid_commitments', {}).values():
        target = route['target']
        if target['name'] in ('stone-furnace', 'steel-furnace'):
            if target['role'] in stone_roles and target['name'] != 'stone-furnace':
                raise CompletionRefused("Fuel target disagrees with a retained stone furnace")
            bind(target['role'], target['unit_number'])
        else:
            components.append(target)
        components.append(route['source'])
        components.extend(route['parts'].values())
    for field in ('coal_commitments', 'outpost_commitments'):
        for saved in getattr(memory, field, {}).values():
            components.extend(saved['parts'].values())

    units = set(furnaces.values())
    if len(units) != len(furnaces):
        raise CompletionRefused("Different furnace roles claim the same unit")
    if any(part['unit_number'] in units or part['role'] in furnaces for part in components):
        raise CompletionRefused("A route component reuses a furnace identity")
    if memory.connector_ownership is not None:
        route_units = units | {part['unit_number'] for part in components}
        for route in memory.connector_ownership['routes'].values():
            for side in ('source', 'target'):
                role, unit = route[side], route[side + '_unit']
                if (role in furnaces or unit in units) and furnaces.get(role) != unit:
                    raise CompletionRefused("Connector endpoint disagrees with a retained furnace")
            if any(cell['unit_number'] in route_units for cell in route['cells']):
                raise CompletionRefused("A connector cell reuses a retained route unit")


def _check_construction(memory: CampaignMemory) -> None:
    if memory.connector_ownership is not None:
        for route in memory.connector_ownership['routes'].values():
            if route['state'] != 'complete' or route['pending'] is not None:
                raise CompletionRefused("Connector route remains unresolved")
    # Funding ends at the first paid component, even between one-step plans.
    solid = getattr(memory, 'solid_commitments', {})
    if any(solid_routes.remaining(saved) for saved in solid.values()):
        raise CompletionRefused("Solid route construction remains unfinished")
    coal = getattr(memory, 'coal_commitments', {})
    targets = getattr(memory, 'coal_targets', ())
    for route in solid.values():
        target = route['target']['role']
        if (target in targets and route['source']['role'] == coal_supply.role(target, 'chest')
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
    for source, saved in inputs.items():
        if not _input_built(saved['parts']):
            raise CompletionRefused("Input route construction remains unfinished")
        if source in successors.ROLES and source not in projects:
            raise CompletionRefused("Growth input lacks a successor project")
    if any(saved['parts'].keys() != output_buffers.PARTS.keys() for saved in outputs.values()):
        raise CompletionRefused("Output buffer construction remains unfinished")
    # Work backwards so both the production window and craft completion
    # are bounded by the next project's start, or by the capture for the last.
    proof_cutoff = memory.last_tick
    for source in sorted(projects, key=lambda role: projects[role]['started_tick'], reverse=True):
        project = projects[source]
        receipt = memory.successor_receipts.get(source)
        if (project['status'] != 'qualified' or not receipt
                or not project['source_unit']
                or not _input_built(receipt['input'])
                or receipt['output'].keys() != output_buffers.PARTS.keys()):
            raise CompletionRefused("Successor project remains unresolved")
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
    _check_furnace_identities(memory)


def check_completion(checkpoint_path: Path, decision_bytes: bytes,
                     session_id: str, target: str) -> None:
    """Admit only the unchanged, typed, completed capture with no durable work.

    The caller must retain its writer lock and other source, attachment and
    cutoff checks throughout the decision and reporting boundary.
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
        # Even a terminal disposition can precede provider acknowledgment.
        if memory.async_decision is not None:
            raise CompletionRefused("Async decision still requires reconciliation")
        if any(getattr(memory, field, None) is not None for field in
               ("coal_funding", "solid_funding", "capital_investment")):
            raise CompletionRefused("Project funding or investment remains live")
        _check_construction(memory)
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
