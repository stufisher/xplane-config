"""Dataref values → named params for the effects, edge events, mute state:
the C++ Sim (engine/src/sim.cpp). Runs on the network side."""

from .config import Config
from .drefs import name_of
from .engine import Engine
from .engine import Event


class Params:
    """Over the C++ Sim; reads gains and settings live from the engine's config"""

    def __init__(self, config: Config, engine: Engine):
        import shaker_engine

        self.config = config
        self._engine = engine._cpp
        self._sim = shaker_engine.Sim(engine._cpp)
        self._sim.quiet_mode = config.quiet

    def reset(self):
        """Forget every value and edge state, keeping online and quiet mode"""
        import shaker_engine

        online, quiet_mode = self.online, self.quiet_mode
        self._sim = shaker_engine.Sim(self._engine)
        self._sim.set_online(online)
        self._sim.quiet_mode = quiet_mode

    def set_online(self, online: bool):
        self._sim.set_online(online)

    @property
    def online(self) -> bool:
        return self._sim.online

    @property
    def quiet_mode(self) -> str:
        return self._sim.quiet_mode

    @quiet_mode.setter
    def quiet_mode(self, mode: str):
        self._sim.quiet_mode = mode

    @property
    def quiet(self) -> bool:
        return self._sim.quiet

    @property
    def mute_reasons(self) -> list[str]:
        return self._sim.mute_reasons

    @property
    def muted(self) -> bool:
        return bool(self._sim.mute_reasons)

    def update(self, changed: dict[str, float], t: float) -> list:
        events = []
        named = {name_of(k): float(v) for k, v in changed.items()}
        for amp, hz, tau_s, effect in self._sim.update(named, t):
            params = {"tau_s": tau_s}
            if hz > 0:
                params["hz"] = hz
            events.append(Event("thump", amp, params, effect))
        return events

    def snapshot(self) -> dict:
        return self._sim.snapshot()
