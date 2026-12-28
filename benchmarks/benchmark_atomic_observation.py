"""Paired real Python adapter paths with fixed fake transport, not native speed."""
from __future__ import annotations
import argparse
import copy
import hashlib
import json
import sys
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace as NS

from jev_factorio.backends.fle import FleBackend
from jev_factorio.backends.observed_factory import ObservedFactory
from jev_factorio.backends.craft_jobs import CraftJobFactory
from jev_factorio.latency_report import distribution

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_OPERATIONS = {
    'legacy_v1': {'calls': {'fair_state': 1, 'player_state': 1, 'campaign_snapshot': 1},
                  'subcalls': {'entities': 1, 'output_inventory': 1, 'nearest': 2}},
    'atomic_v2': {'calls': {'campaign_snapshot': 1}, 'subcalls': {}},
}

WIRE_ONLY_DIAGNOSTICS = ('observation_snapshot_schema', 'observation_query_bounds',
                         'observation_anchor_diagnostics')


def game_facts(value: dict) -> dict:
    """Compare gameplay facts, retaining diagnostics separately in the report.

    The versioned atomic observer adds bounded search metadata unavailable to
    the legacy path; it is not an extra game entity, inventory or receipt.
    """
    facts = copy.deepcopy(value)
    for key in WIRE_ONLY_DIAGNOSTICS:
        facts['factory'].pop(key, None)
    return facts


def benchmark(samples: int = 100) -> dict:
    if type(samples) is not int or not 20 <= samples <= 10000:
        raise ValueError('samples must be between 20 and 10000')
    sys.path.insert(0, str(ROOT / 'tests'))
    from test_atomic_observation import envelope
    env = NS(Position=lambda **kw: NS(**kw),
             Resource=NS(Water='water', CrudeOil='crude-oil'),
             Prototype=NS(BurnerMiningDrill='drill', WoodenChest='chest'))
    old = sys.modules.get('fle.env')
    sys.modules['fle.env'] = env
    try:
        arms = {}
        legacy_fingerprints = []
        for atomic in (False, True):
            payload = envelope()
            payload['factory']['craft_job_inventory'] = {'tick':10, 'items':{'coal':8}}
            payload['targets'] = {'iron-ore':{'name':'iron-ore','position':{'x':6,'y':8},'surface_index':1}}
            payload['anchors'] = {'water':{'name':'water','position':{'x':3,'y':6},'surface_index':1},
                'crude-oil':{'name':'crude-oil','position':{'x':5,'y':4},'surface_index':1}}
            # The oil witness is two tiles from the actor: the first 256-tile
            # query succeeds, so the encoded search diagnostic must say 256.
            payload['anchor_diagnostics']['oil']['radius'] = 256
            payload['bootstrap'] = {'placed_entities':['burner-mining-drill','wooden-chest'],
                'drill':{'name':'burner-mining-drill','unit_number':51,'position':{'x':0,'y':0},
                    'drop_position':{'x':2,'y':0},'fuel':{'coal':3},'status':'working'},
                'output_connected':True,'iron_ore_collected':7,'query_limit':129}
            legacy = {key:copy.deepcopy(value) for key,value in payload.items()
                      if key in {'session_id','actor_unit','surface_index','factory','targets','cache'}}
            legacy['schema'] = 1
            wire = 'JEV_SNAPSHOT|' + json.dumps(payload if atomic else legacy)
            live = json.dumps({'tick':10,'session_id':'atomic-fixture','position':[3,4]})
            actual_calls, actual_helpers = Counter(), Counter()
            class Client:
                def send_command(self, command):
                    if 'observation_snapshot' in command:
                        name = 'campaign_snapshot'
                    elif 'fair.observe' in command:
                        name = 'fair_state'
                    elif 'position={agent.position' in command:
                        name = 'player_state'
                    else:
                        name = 'other'
                    actual_calls[name] += 1
                    return wire if name == 'campaign_snapshot' else live
            class Tools:
                def inspect_inventory(self, entity=None):
                    actual_helpers['output_inventory' if entity is not None else 'inventory'] += 1
                    return {'iron-ore':7} if entity else {'coal':8}
                def get_entities(self, names):
                    actual_helpers['entities'] += 1
                    return [NS(name='burner-mining-drill',unit_number=51,
                        position=NS(x=0,y=0),drop_position=NS(x=2,y=0),fuel={'coal':3},status=NS(value='working')),
                        NS(name='wooden-chest',unit_number=52,position=NS(x=2,y=0))]
                def nearest(self, name):
                    actual_helpers['nearest'] += 1
                    return NS(**payload['anchors'][name]['position'])
            backend=FleBackend();backend.consolidated_observations=True
            backend._instance=NS(namespace=Tools(),rcon_client=Client())
            # Count the same fair-control transport path as production instead
            # of disguising a direct Python response as an omitted request.
            class Fair:
                def call(self, *args):
                    backend._instance.rcon_client.send_command('storage.fair.observe()')
                    return copy.deepcopy(payload['controls'])
            backend._fair=Fair()
            native=ObservedFactory.__new__(ObservedFactory);native.backend=backend
            native._discovery_epoch=0;native.catalog=NS(version='2.0.77')
            if atomic: native.coherent_observation_version=2
            wrapper=CraftJobFactory.__new__(CraftJobFactory);wrapper.native=native
            backend._factory=wrapper
            wall,cpu,counts=[],[],[]
            arm = 'atomic_v2' if atomic else 'legacy_v1'
            for sample in range(samples):
                actual_calls.clear()
                actual_helpers.clear()
                start, cstart=time.perf_counter_ns(),time.process_time_ns()
                result=backend.observe()
                cpu.append(time.process_time_ns()-cstart);wall.append(time.perf_counter_ns()-start)
                profile=backend.last_observation_profile
                measured = {key: {name: row['count'] for name, row in profile[key].items()}
                            for key in ('calls', 'subcalls')}
                actual = {'calls': dict(actual_calls), 'subcalls': dict(actual_helpers)}
                if actual != EXPECTED_OPERATIONS[arm] or measured != actual:
                    raise AssertionError(f'operation counts differ for {arm} sample {sample + 1}')
                counts.append({'rpc':sum(actual_calls.values()),
                    'helpers':sum(actual_helpers.values())})
                meaning=result.for_jev()
                # Canonical JSON distinguishes booleans from numbers; retain only
                # a fixed-size digest per legacy sample, outside the timed call.
                facts=json.dumps(game_facts(meaning), sort_keys=True, separators=(',', ':'),
                                 allow_nan=False).encode('utf-8')
                fingerprint=hashlib.sha256(facts).digest()
                if not atomic:
                    legacy_fingerprints.append(fingerprint)
                elif fingerprint != legacy_fingerprints[sample]:
                    raise AssertionError(f'fixture facts differ at sample {sample + 1}')
            anchor_diagnostics=copy.deepcopy(meaning['factory'].get('observation_anchor_diagnostics'))
            arms[arm]={
                'wall_ns':distribution(wall),'process_cpu_ns':distribution(cpu),
                'logical_operations_per_observation':counts[0],
                'wire_response_bytes':len(wire.encode()),
                'anchor_diagnostics':anchor_diagnostics,
            }
        paths=['src/jev_factorio/backends/fle.py','src/jev_factorio/backends/observed_factory.py',
               'src/jev_factorio/backends/atomic_observation.py','src/jev_factorio/backends/craft_jobs.py',
               'src/jev_factorio/lua/observation_v2.lua','benchmarks/benchmark_atomic_observation.py']
        return {'schema':1,'evidence_kind':'fixed_fake_transport_real_python_adapters',
            'samples_per_arm':samples,'matching_game_facts':True,'arms':arms,
            'diagnostics_excluded_from_fact_equality':list(WIRE_ONLY_DIAGNOSTICS),
            'source_sha256':{p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in paths},
            'native_speedup_inferred':False,'native_game_executed':False,
            'limitation':'Preencoded fake envelopes; no server, network, entity conversion or dynamic world workload. Native v2 adds protocol/query-bound/anchor diagnostics.'}
    finally:
        if old is None: sys.modules.pop('fle.env',None)
        else: sys.modules['fle.env']=old


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples',type=int,default=100)
    print(json.dumps(benchmark(parser.parse_args().samples),sort_keys=True,indent=2))
