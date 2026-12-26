"""Ground services: chocks, external power, pushback and the ground service
commands"""

import logging

from ..core.feature import BaseFeature
from ..core.rest import REST
from ..core.udp import UDP
from .drefs import CHOCKS_DREF
from .drefs import CHOCKS_SUB
from .drefs import EXT_POWER_SUB
from .drefs import EXT_POWER_TOGGLE_CMD
from .drefs import GROUND_COMMANDS
from .drefs import PUSHBACK_SUB

logger = logging.getLogger(__name__)

# Offline chocks, external power and pushback at the start
OFFLINE_STATE = {"chocks": True, "ext_power": True, "pushback": False}


class GroundServices(BaseFeature):
    """Reads the subscribed state from drefs and changes it over rest"""

    def __init__(self, drefs: REST | UDP, rest: REST):
        self._drefs = drefs
        self._rest = rest

    @property
    def state(self) -> dict[str, bool | None]:
        """Chocks in, external power on and a pushback tug attached; None
        until the sim sends each"""
        value = self._drefs.get_dref_value
        return {
            name: None if v is None else bool(v)
            for name, v in (
                ("chocks", value(CHOCKS_SUB)),
                ("ext_power", value(EXT_POWER_SUB)),
                ("pushback", value(PUSHBACK_SUB)),
            )
        }

    async def set_chocks(self, on: bool):
        await self._rest.set_dataref(CHOCKS_DREF, int(on))
        logger.info(f"Chocks {'in' if on else 'removed'}")

    async def toggle_ext_power(self):
        await self._rest.execute_command(EXT_POWER_TOGGLE_CMD)
        logger.info("External power toggled")

    async def command(self, name: str):
        """Run one of GROUND_COMMANDS by name"""
        command = GROUND_COMMANDS[name]
        logger.info(f"Ground services: {command}")
        await self._rest.execute_command(command)


class OfflineGroundServices(GroundServices, offline=True):
    """Stand-in ground services for --offline, kept here as the sim would"""

    def __init__(self, drefs: REST | UDP, rest: REST):
        super().__init__(drefs, rest)
        self._state = dict(OFFLINE_STATE)

    @property
    def state(self) -> dict[str, bool]:
        return dict(self._state)

    async def set_chocks(self, on: bool):
        self._state["chocks"] = on

    async def toggle_ext_power(self):
        self._state["ext_power"] = not self._state["ext_power"]

    async def command(self, name: str):
        """Pushback commands attach the tug, pushback_stop detaches it"""
        if name.startswith("pushback"):
            self._state["pushback"] = name != "pushback_stop"
