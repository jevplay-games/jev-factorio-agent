"""Omitted gameplay labels must not bypass capture redaction."""
from copy import deepcopy
import gzip
import json

from jev_factorio.acceptance_capture import capture, verify
from jev_factorio.acceptance_io import canonical, sha256
from jev_factorio.research_log import REDACTED
from test_native_acceptance import source_files


def test_omission_labels_are_redacted_and_collisions_counted(tmp_path):
    args, rows = source_files(tmp_path / 'inputs')
    first, second = 'synthetic-secret-alpha', 'synthetic-secret-beta'
    row = deepcopy(rows[0])
    row.update({f'extra-{first}': 1, f'extra-{second}': 2,
                f'extra-{REDACTED}': 3, 'ordinary_top': 4,
                'https://example.invalid/private': 5})
    for label in ('state', 'after_state'):
        row[label]['factory'].update({f'extra-{first}': 1, f'extra-{second}': 2,
                                      f'extra-{REDACTED}': 3, 'ordinary_factory': 4})
    source = canonical(row) + canonical(row)
    args['gameplay'].write_bytes(source)
    manifest = capture(**args, environ={'API_KEY': first, 'ACCESS_TOKEN': second})
    stored = json.loads((args['output'] / 'capture-manifest.json').read_bytes())
    verified = verify(args['output'])
    payload = gzip.decompress((args['output'] / 'gameplay.jsonl.gz').read_bytes())
    assert manifest == stored == verified['capture-manifest']
    for value in (json.dumps(manifest), json.dumps(verified), payload.decode()):
        assert first not in value and second not in value
        assert 'https://example.invalid/private' not in value
    omissions = manifest['projection_omissions']
    assert omissions[f'top:extra-{REDACTED}'] == 6
    assert omissions[f'factory:extra-{REDACTED}'] == 12
    assert omissions[f'top:{REDACTED}'] == 2
    assert omissions['top:ordinary_top'] == 2
    assert omissions['factory:ordinary_factory'] == 4
    assert manifest['source_gameplay_sha256'] == sha256(source)
    assert manifest['decompressed_sha256'] == sha256(payload)
    assert all('ordinary_top' not in item and
               'ordinary_factory' not in item['state']['factory'] and
               'ordinary_factory' not in item['after_state']['factory']
               for item in verified['rows'])
