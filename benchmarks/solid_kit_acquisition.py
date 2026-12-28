"""Reproducible API-shaped fixture; never launches Factorio or a model provider."""
from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tests')]
from test_solid_kit_acquisition import kit_loop
from solid_routes_fixtures import ROUTE, row
from jev_factorio import solid_routes


def _check_inventory(stock):
    if any(type(value) is not int or value < 0 for value in stock.values()):
        raise RuntimeError('Fixture inventory is invalid')


def _spend(stock, item, amount):
    if stock.get(item, 0) < amount:
        raise RuntimeError(f'Fixture lacks {item} at the time of payment')
    stock[item] -= amount


def _outputs(state):
    return {role: dict(entity['output']) for role, entity in state.factory['entities'].items()
            if 'output' in entity}


def _fund(stock, outputs, recipes, calls):
    for action, parameters in calls:
        if action == 'factory_extract':
            quantity = parameters.get('quantity')
            source = outputs.get(parameters.get('role'))
            item = parameters.get('item')
            if type(quantity) is not int or quantity <= 0 or source is None:
                raise RuntimeError('Fixture extraction is invalid')
            _spend(source, item, quantity)
            stock[item] = stock.get(item, 0) + quantity
        else:
            batches = parameters.get('batches')
            recipe = recipes.get(parameters.get('recipe'))
            if type(batches) is not int or batches <= 0 or recipe is None:
                raise RuntimeError('Fixture craft is invalid')
            for ingredient in recipe['ingredients']:
                _spend(stock, ingredient['name'], ingredient['amount'] * batches)
            for product in recipe['products']:
                item = product['name']
                stock[item] = stock.get(item, 0) + product['amount'] * batches


def run_fixture() -> dict:
    with TemporaryDirectory(prefix='solid-kit-fixture-') as folder:
        loop, backend = kit_loop(Path(folder))
        before = dict(backend.state.inventory)
        _check_inventory(before)
        outputs = _outputs(backend.state)
        with redirect_stdout(StringIO()):
            for _ in range(20):
                result = loop.step()
                if not result['verified']:
                    raise RuntimeError('Fixture failed to verify its next paid step')
                _check_inventory(backend.state.inventory)
                if row(backend.state)['state'] == 'ready':
                    break
            loop._observe()
        route = row(backend.state)
        try:
            observed = solid_routes.routes(backend.state).get(ROUTE)
            valid_route = (observed == route and route['state'] == 'ready'
                           and solid_routes.current(route, backend.state))
        except (ValueError, KeyError, TypeError, AttributeError):
            valid_route = False
        if not valid_route:
            raise RuntimeError('Fixture did not construct its bounded corridor')
        _check_inventory(backend.state.inventory)
        calls = backend.calls
        first_build = next((i for i, (action, _) in enumerate(calls)
                            if action == solid_routes.COMMAND), len(calls))
        if (first_build == 0 or first_build == len(calls)
                or any(action not in {'factory_craft', 'factory_extract'}
                       for action, _ in calls[:first_build])
                or len(calls[first_build:]) != len(route['steps'])):
            raise RuntimeError('Fixture action sequence does not fund and build the corridor')
        stock = before.copy()
        _fund(stock, outputs, loop.catalog.recipes, calls[:first_build])
        for (action, parameters), step in zip(calls[first_build:], route['steps']):
            paid = route['parts'].get(step['part'], {})
            if (action != solid_routes.COMMAND or parameters.get('route') != ROUTE
                    or parameters.get('layout') != route['layout']
                    or parameters.get('part') != step['part']
                    or parameters.get('receipt') != paid.get('receipt')):
                raise RuntimeError('Fixture construction call does not match its paid component')
            _spend(stock, step['name'], 1)
        if stock != backend.state.inventory or outputs != _outputs(backend.state):
            raise RuntimeError('Fixture inventory does not match recorded payments')
        if loop.memory.solid_funding is not None:
            raise RuntimeError('Fixture retained funding after construction')
        if loop.memory.solid_commitments.get(ROUTE) != solid_routes.commitment(route):
            raise RuntimeError('Fixture did not retain the paid commitment')
        if loop.memory.failures:
            raise RuntimeError('Fixture recorded unexpected failures')
        flow_proven = solid_routes.flow_complete(ROUTE, route['layout'], backend.state)
        if flow_proven:
            raise RuntimeError('Fixture unexpectedly claims flow evidence')
        return {'schema': 1, 'evidence_kind': 'deterministic_fixture',
                'native_acceptance': False, 'deployed': False,
                'inventory_before': before, 'inventory_after': dict(backend.state.inventory),
                'actions': [action for action, _ in backend.calls],
                'paid_components': len(route['parts']),
                'construction_actions': sum(action == solid_routes.COMMAND for action, _ in backend.calls),
                'funding_released': loop.memory.solid_funding is None,
                'paid_commitment_retained': ROUTE in loop.memory.solid_commitments,
                'flow_proven': flow_proven,
                'failures': dict(loop.memory.failures),
                'limits': ['API-shaped fixture, not Factorio physics',
                           'No native science, latency, resource or paid-coal proof']}


if __name__ == '__main__':
    print(json.dumps(run_fixture(), indent=2, sort_keys=True, allow_nan=False))
