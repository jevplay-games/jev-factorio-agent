"""Current, unpaid coal economics inputs; no admission or payment authority.

This deliberately prices acquisition at zero only when the *entire* kit is
already carried and unreserved. A forecast cannot turn collectible machine
output, queued crafting, or another project's hold into paid stock.
"""
from __future__ import annotations

from collections import Counter

from .. import coal_supply, solid_routes
from ..coal_economic_observation import ManualCycleFacts, NativeEconomics
from ..memory import CampaignMemory
from ..telemetry import validate_attempt
from . import coal_funding, solid_funding
from .coal_economic_proof import KIT_ITEMS, digest
from .demand import SupplyLedger


def prepaid_kit(snapshot, catalog, memory: CampaignMemory) -> dict:
    """Bind a whole unstarted kit to one current native snapshot and catalog."""
    if (not isinstance(memory, CampaignMemory) or memory.session_id != snapshot.session_id
            or memory.status != 'running' or memory.pending is not None
            or memory.active_plan is not None or memory.attempt is not None
            or memory.transfer_recovery is not None
            or memory.capital_investment is not None
            or getattr(memory, 'background_job', None) is not None
            or getattr(memory, 'background_attempt', None) is not None
            or getattr(memory, 'solid_funding', None) is not None
            or getattr(memory, 'coal_funding', None) is not None
            or not isinstance(memory.reservations, dict)
            or not isinstance(getattr(memory, 'solid_commitments', None), dict)
            or not isinstance(getattr(memory, 'coal_commitments', None), dict)
            or memory.coal_commitments):
        raise ValueError('Coal kit evidence requires a reconciled idle checkpoint')
    if (snapshot.factory.get('coal_supply', {}).get('protocol') != 2
            or snapshot.factory['coal_supply'].get('admission', {}).get('qualified') is not False):
        raise ValueError('Coal kit evidence requires the closed native treatment')
    rows = coal_funding.proposal(snapshot)
    connector = snapshot.factory.get('connector_ownership')
    if (not isinstance(connector, dict) or connector.get('protocol') != 1
            or connector.get('session_id') != snapshot.session_id
            or connector.get('tick') != snapshot.tick or connector.get('active') is not None
            or not isinstance(connector.get('routes'), (dict, list))):
        raise ValueError('Coal kit has unresolved connector work')
    connector_routes = connector['routes'] if connector['routes'] != [] else {}
    if (not isinstance(connector_routes, dict)
            or any(not isinstance(route, dict) or route.get('state') != 'complete'
                   or route.get('owned') is not True or route.get('pending') is not None
                   for route in connector_routes.values())
            or any(row['pending'] for row in solid_routes.routes(snapshot).values())):
        raise ValueError('Coal kit has unresolved route work')
    if set(rows) != set(snapshot.factory['coal_supply']['targets']):
        raise ValueError('Coal kit evidence lacks the whole unpaid bundle')
    kit = coal_supply.remaining_kit(rows, snapshot)
    if not isinstance(kit, dict) or set(kit) != KIT_ITEMS:
        raise ValueError('Coal kit evidence has an unsupported bill')
    reserved = Counter()
    for held in memory.reservations.values():
        if not isinstance(held, dict):
            raise ValueError('Coal kit checkpoint reservations are invalid')
        reserved.update(held)
    for saved in memory.solid_commitments.values():
        reserved.update(solid_routes.remaining(saved))
    ledger = SupplyLedger.capture(snapshot, catalog, reserved=dict(reserved))
    carried = {}
    for name, count in kit.items():
        if type(count) is not int or not 1 <= count <= 200:
            raise ValueError('Coal kit evidence has an invalid quantity')
        available = ledger.carried.get(name, 0)
        if type(available) not in (int, float) or available < count:
            raise ValueError('Coal kit is not fully carried and unreserved')
        carried[name] = count
    catalog_sha256 = solid_funding.bill_catalog_digest(kit, snapshot, catalog)
    basis = {'schema': 'jev.coal-prepaid-kit.v1', 'session_id': snapshot.session_id,
             'tick': snapshot.tick, 'bundle': coal_funding.bundle(rows),
             'kit': kit, 'carried_unreserved': carried,
             'checkpoint_reservations': dict(reserved),
             'catalog_sha256': catalog_sha256}
    return {'kit': kit, 'catalog_sha256': catalog_sha256,
            'acquisition_actor_ticks_forecast': 0,
            'acquisition_evidence_sha256': digest(basis),
            'basis': basis, 'mutation_authorized': False}


def verified_coal_deliveries(native: NativeEconomics, snapshot, memory: CampaignMemory,
                             receipt_ids: list[str]) -> dict:
    """Join each target's exact native transfer receipt to a verified attempt.

    This proves deliveries only. A complete manual cycle additionally needs a
    native gather receipt and a conservative actor-work lower bound.
    """
    if (type(native) is not NativeEconomics or not isinstance(memory, CampaignMemory)
            or memory.session_id != snapshot.session_id
            or snapshot.session_id != native.epoch.session_id
            or type(snapshot.tick) is not int or type(native.epoch.tick) is not int
            or snapshot.tick != native.epoch.tick or native.mutation_authorized is not False
            or not isinstance(receipt_ids, list) or len(receipt_ids) != len(native.sources)
            or any(not isinstance(value, str) or not 1 <= len(value) <= 128
                   for value in receipt_ids)
            or len(set(receipt_ids)) != len(receipt_ids)
            or not isinstance(memory.attempt_outcomes, list)
            or len(memory.attempt_outcomes) > 64):
        raise ValueError('Coal manual delivery owner or receipt set is unbound')
    receipts = snapshot.factory.get('receipts')
    if receipts == []:
        receipts = {}
    if not isinstance(receipts, dict):
        raise ValueError('Native transfer receipts are unavailable')
    selected = []
    used_attempts = set()
    for source, receipt_id in zip(native.sources, receipt_ids):
        row = receipts.get(receipt_id)
        if (not isinstance(row, dict) or set(row) != {'role', 'item', 'quantity',
                'unit_number', 'extracting', 'tick'}
                or row['role'] != source.target_role or row['item'] != 'coal'
                or type(row['unit_number']) is not int
                or row['unit_number'] != source.target_unit or row['extracting'] is not False
                or type(row['quantity']) is not int or not 1 <= row['quantity'] <= 200
                or type(row['tick']) is not int or not 0 <= row['tick'] <= snapshot.tick):
            raise ValueError('Coal delivery native receipt differs from target')
        matches = [attempt for attempt in memory.attempt_outcomes
                   if attempt.get('receipt') == receipt_id]
        if len(matches) != 1:
            raise ValueError('Coal delivery lacks one verified controller attempt')
        attempt = matches[0]
        validate_attempt(attempt, finished=True)
        if (attempt['id'] in used_attempts or attempt['action'] != 'factory_insert'
                or attempt['outcome'] != 'verified'
                or attempt['expected_unit_number'] != source.target_unit
                or not attempt['started_tick'] <= row['tick'] <= attempt['finished_tick'] <= snapshot.tick):
            raise ValueError('Coal delivery attempt does not bind its native receipt')
        used_attempts.add(attempt['id'])
        selected.append({'receipt': receipt_id, 'target_role': source.target_role,
                         'target_unit': source.target_unit, 'coal': row['quantity'],
                         'native_tick': row['tick'], 'attempt_id': attempt['id'],
                         'started_tick': attempt['started_tick'],
                         'finished_tick': attempt['finished_tick']})
    if [row['native_tick'] for row in selected] != sorted(row['native_tick'] for row in selected):
        raise ValueError('Coal delivery receipts are not ordered')
    basis = {'schema': 'jev.coal-manual-deliveries.v1', 'session_id': snapshot.session_id,
             'tick': snapshot.tick, 'bundle_sha256': native.bundle_sha256,
             'deliveries': selected}
    return {'basis': basis, 'receipts_sha256': digest(basis),
            'cycle_complete': False, 'mutation_authorized': False}


def decoded_gather_work(native: NativeEconomics, snapshot, memory: CampaignMemory,
                        journal: dict, attempt_id: str) -> dict:
    """Check the proposed v1 native actor-busy journal against one gather attempt.

    This is a *decoder contract*, not an authenticity claim. The v1 journal
    producer and its source-bound installation are required before its counts
    may be used in a coal payback or a completed manual-cycle proof. In
    particular, controller attempt elapsed time is never actor-busy time.
    """
    keys = {'schema', 'status', 'session_id', 'actor_index', 'actor_unit', 'surface_index',
            'force_index', 'receipt', 'resource', 'started_tick',
            'finished_tick', 'coal_before', 'coal_after', 'walking_ticks',
            'mining_ticks', 'pending', 'overflow', 'fault'}
    if (type(native) is not NativeEconomics or not isinstance(memory, CampaignMemory)
            or memory.session_id != snapshot.session_id
            or memory.session_id != native.epoch.session_id
            or type(snapshot.tick) is not int or type(native.epoch.tick) is not int
            or snapshot.tick < 0
            or snapshot.tick != native.epoch.tick
            or native.mutation_authorized is not False
            or not isinstance(journal, dict) or set(journal) != keys
            or journal['schema'] != 'jev.coal-manual-gather.v1'
            or journal['status'] != 'complete' or journal['pending'] is not False
            or journal['overflow'] is not False or journal['fault'] is not False
            or journal['session_id'] != snapshot.session_id
            or type(journal['actor_index']) is not int
            or journal['actor_index'] != native.epoch.actor_index
            or type(journal['actor_unit']) is not int
            or journal['actor_unit'] != native.actor_unit
            or type(journal['surface_index']) is not int
            or journal['surface_index'] != native.epoch.surface_index
            or type(journal['force_index']) is not int
            or journal['force_index'] != native.epoch.force_index
            or journal['resource'] != 'coal'
            or not isinstance(attempt_id, str) or not attempt_id
            or not isinstance(journal['receipt'], str)
            or not 1 <= len(journal['receipt']) <= 128
            or not isinstance(memory.attempt_outcomes, list)
            or len(memory.attempt_outcomes) > 64):
        raise ValueError('Coal gather journal owner or state is unbound')
    started, finished = journal['started_tick'], journal['finished_tick']
    before, after = journal['coal_before'], journal['coal_after']
    walking, mining = journal['walking_ticks'], journal['mining_ticks']
    if (type(started) is not int or type(finished) is not int
            or not 0 <= started < finished <= snapshot.tick
            or type(before) is not int or type(after) is not int
            or not 0 <= before < after <= 1_000_000
            or not 1 <= after - before <= 200
            or type(walking) is not int or type(mining) is not int
            or not 0 <= walking <= finished - started
            or not 1 <= mining <= finished - started
            or walking + mining > finished - started):
        raise ValueError('Coal gather journal has invalid work or inventory delta')
    if any(not isinstance(row, dict) for row in memory.attempt_outcomes):
        raise ValueError('Coal gather checkpoint attempt history is invalid')
    if sum(row.get('receipt') == journal['receipt'] for row in memory.attempt_outcomes) != 1:
        raise ValueError('Coal gather receipt is reused in checkpoint history')
    matches = [row for row in memory.attempt_outcomes if row.get('id') == attempt_id]
    if len(matches) != 1:
        raise ValueError('Coal gather lacks one controller attempt')
    attempt = matches[0]
    validate_attempt(attempt, finished=True)
    if (attempt['action'] != 'factory_gather' or attempt['outcome'] != 'verified'
            or attempt['receipt'] != journal['receipt']
            or attempt['started_tick'] > started
            or not finished <= attempt['finished_tick'] <= snapshot.tick):
        raise ValueError('Coal gather attempt does not bind native journal')
    basis = {'schema': 'jev.coal-gather-work-decoded.v1',
             'session_id': snapshot.session_id, 'tick': snapshot.tick,
             'bundle_sha256': native.bundle_sha256,
             'journal': journal}
    return {'basis': basis, 'journal_sha256': digest(basis),
            'gathered_coal': after - before,
            'reported_actor_busy_ticks': walking + mining,
            'native_producer_qualified': False,
            'cycle_complete': False, 'mutation_authorized': False}


def bound_manual_cycle_attempts(native: NativeEconomics, snapshot, memory: CampaignMemory,
                                gather_receipt: str, delivery_receipts: list[str]) -> dict:
    """Join selected v5 native rows to verified checkpoint attempts, diagnostically.

    Matching inventory deltas and deliveries cannot prove that the same coal
    units supplied those consumers, nor that future manual cycles are needed.
    """
    manual = getattr(native, 'manual_cycle', None)
    if (type(native) is not NativeEconomics or type(manual) is not ManualCycleFacts
            or native.mutation_authorized is not False
            or native.native_payback_proven is not False
            or manual.attempts_bound is not False or manual.cycle_complete is not False
            or not isinstance(memory, CampaignMemory)
            or memory.session_id != snapshot.session_id
            or native.epoch.session_id != snapshot.session_id
            or type(snapshot.tick) is not int or type(native.epoch.tick) is not int
            or snapshot.tick < 0
            or native.epoch.tick != snapshot.tick
            or not isinstance(gather_receipt, str)
            or not 1 <= len(gather_receipt) <= 128
            or not isinstance(delivery_receipts, list)
            or len(delivery_receipts) != len(native.sources)
            or any(not isinstance(receipt, str) or not 1 <= len(receipt) <= 128
                   for receipt in delivery_receipts)
            or len(set(delivery_receipts)) != len(delivery_receipts)
            or not isinstance(memory.attempt_outcomes, list)
            or len(memory.attempt_outcomes) > 64):
        raise ValueError('Manual cycle owner or receipt set is unbound')
    gather = [row for row in manual.gathers if row.receipt == gather_receipt]
    if len(gather) != 1:
        raise ValueError('Manual gather receipt is unavailable')
    selected = []
    for source, receipt in zip(native.sources, delivery_receipts):
        matches = [row for row in manual.deliveries if row.receipt == receipt]
        if (len(matches) != 1 or matches[0].role != source.target_role
                or matches[0].unit != source.target_unit
                or matches[0].tick < gather[0].finished_tick):
            raise ValueError('Manual delivery receipt differs from current source')
        selected.append(matches[0])
    if [row.tick for row in selected] != sorted(row.tick for row in selected):
        raise ValueError('Manual delivery receipts are unordered')
    receipts = [gather_receipt, *delivery_receipts]
    if len(set(receipts)) != len(receipts):
        raise ValueError('Manual receipt is reused')
    attempts = []
    for receipt, row, action in [(gather_receipt, gather[0], 'factory_gather'),
                                 *((receipt, item, 'factory_insert')
                                   for receipt, item in zip(delivery_receipts, selected))]:
        matches = [attempt for attempt in memory.attempt_outcomes
                   if isinstance(attempt, dict) and attempt.get('receipt') == receipt]
        if len(matches) != 1:
            raise ValueError('Manual receipt lacks one controller attempt')
        attempt = matches[0]
        validate_attempt(attempt, finished=True)
        if (attempt['action'] != action or attempt['outcome'] != 'verified'
                or attempt['finished_tick'] > snapshot.tick
                or (action == 'factory_gather'
                    and (attempt['started_tick'] > row.started_tick
                         or attempt['finished_tick'] < row.finished_tick))
                or (action == 'factory_insert'
                    and (attempt['expected_unit_number'] != row.unit
                         or not attempt['started_tick'] <= row.tick <= attempt['finished_tick']))):
            raise ValueError('Manual native receipt differs from verified attempt')
        attempts.append(attempt['id'])
    if len(set(attempts)) != len(attempts):
        raise ValueError('Manual controller attempt is reused')
    basis = {'schema': 'jev.coal-manual-cycle-attempts.v1',
             'session_id': snapshot.session_id, 'tick': snapshot.tick,
             'native_raw_sha256': native.raw_sha256,
             'journal_asset_sha256': manual.journal_asset_sha256,
             'bundle_sha256': native.bundle_sha256,
             'gather_receipt': gather_receipt,
             'delivery_receipts': delivery_receipts,
             'attempt_ids': attempts}
    return {'basis': basis, 'receipt_sha256': digest(basis),
            'reported_actor_busy_ticks': gather[0].walking_ticks + gather[0].mining_ticks,
            'cycle_complete': False, 'native_payback_proven': False,
            'mutation_authorized': False}
