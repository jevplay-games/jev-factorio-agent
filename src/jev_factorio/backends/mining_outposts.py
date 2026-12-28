"""Paid, native outpost builder; no retries or independent observer wrappers."""
from __future__ import annotations

from ..iteration_timing import decode_native
from importlib.resources import files
from types import SimpleNamespace

from ..mining_outposts import COMMAND, validate
from ..telemetry import Trace, phase
from .observed_factory import invalidate_discovery


class MiningOutpostFactory:
    def __init__(self, native) -> None:
        self.native = native
        if getattr(native.backend, '_native_attachment', None) is not None:
            from .native_attachment import require_asset
            require_asset(native.backend._native_attachment, 'mining_outposts')
        else:
            native.command(files('jev_factorio').joinpath('lua/mining_outposts.lua').read_text())

    def __getattr__(self, name):
        return getattr(self.native, name)

    def execute(self, action: str, parameters: dict, *, trace: Trace | None = None) -> str:
        if action != COMMAND:
            if trace is None:
                return self.native.execute(action, parameters)
            return self.native.execute(action, parameters, trace=trace)
        validate(parameters)
        invalidate_discovery(self.native)
        with phase('entity_lookup', trace):
            target = decode_native(self.native.call('prepare_mining_outpost', parameters))
        with phase('approach', trace):
            self.native.backend._fair.approach(SimpleNamespace(**target['position']), target['name'])
        with phase('transfer_rpc', trace):
            self.native.call('build_mining_outpost', parameters)
        return 'Paid outpost component returned; native receipt and ore flow require observation'
