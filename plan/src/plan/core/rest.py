import asyncio
import base64
import json
import logging
import re
import time
import typing

import httpx
import websockets
from websockets.asyncio.client import connect

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

# os.environ["WEBSOCKETS_BACKOFF_FACTOR"] = "1"

BUTTON_MAP = {
    "FPLN": "AirbusFBW/MCDU1Fpln",
    "INIT": "AirbusFBW/MCDU1Init",
    "PERF": "AirbusFBW/MCDU1Perf",
    "CLR": "AirbusFBW/MCDU1KeyClear",
}

NAV_MAP = {
    "UP": "AirbusFBW/MCDU1SlewUp",
    "DOWN": "AirbusFBW/MCDU1SlewDown",
    "LEFT": "AirbusFBW/MCDU1SlewLeft",
    "RIGHT": "AirbusFBW/MCDU1SlewRight",
}

LRMAP = {
    "1L": "AirbusFBW/MCDU1LSK1L",
    "2L": "AirbusFBW/MCDU1LSK2L",
    "3L": "AirbusFBW/MCDU1LSK3L",
    "4L": "AirbusFBW/MCDU1LSK4L",
    "5L": "AirbusFBW/MCDU1LSK5L",
    "6L": "AirbusFBW/MCDU1LSK6L",
    "1R": "AirbusFBW/MCDU1LSK1R",
    "2R": "AirbusFBW/MCDU1LSK2R",
    "3R": "AirbusFBW/MCDU1LSK3R",
    "4R": "AirbusFBW/MCDU1LSK4R",
    "5R": "AirbusFBW/MCDU1LSK5R",
    "6R": "AirbusFBW/MCDU1LSK6R",
}

CHARACTER_MAP = {
    "/": "AirbusFBW/MCDU1KeySlash",
    ".": "AirbusFBW/MCDU1KeyDecimal",
    " ": "AirbusFBW/MCDU1KeySpace",
    "KEY": "AirbusFBW/MCDU1Key",
}

CONTENT = [
    "AirbusFBW/MCDU1cont1",
    "AirbusFBW/MCDU1cont2",
    "AirbusFBW/MCDU1cont3",
    "AirbusFBW/MCDU1cont4",
    "AirbusFBW/MCDU1cont5",
    "AirbusFBW/MCDU1cont6",
]


def get_dref_and_index(dataref: str):
    dref_and_opts = dataref.split(",")
    match = re.search(r"\[(\d+)\]", dref_and_opts[0])
    if match:
        dref_key = re.sub(r"\[\d+\]", "", dref_and_opts[0])
        index = match.group(1)
        return dref_key, index

    return dataref, None


class REST:
    def __init__(
        self,
        host: str = "localhost",
        on_drefs_changed: typing.Callable[[dict[str, float]], None] | None = None,
        port: int = 8086,
    ):
        self._client = httpx.AsyncClient(verify=False)  # noqa: S501 - plain http
        self._base_url = f"http://{host}:{port}/api/v3"
        self._commands = "/commands"
        self._datarefs = "/datarefs"

        self.__commands: dict[str, int] = {}
        self.__datarefs: dict[str, dict[str, typing.Any]] = {}

        self._dref_cache = {}
        self._websocket_running = True
        self._websocket = None
        self._on_drefs_changed = on_drefs_changed

        self._xplane_running = False
        self._xplane_ready = False

    async def _init(self):
        await self.resolve_rest()

    async def resolve_rest(self):
        """Fetch the dataref and command IDs, replacing any from an earlier
        X-Plane session"""
        was_running = self._xplane_running
        self._xplane_running = False
        try:
            success = True
            resp = await self._client.get(self._base_url + self._commands)
            if resp.status_code == 200:
                self.__commands = {
                    row["name"]: row["id"] for row in resp.json()["data"]
                }
            else:
                success = False

            resp = await self._client.get(self._base_url + self._datarefs)
            if resp.status_code == 200:
                self.__datarefs = {
                    row["name"]: {"id": row["id"], "type": row["value_type"]}
                    for row in resp.json()["data"]
                }
            else:
                success = False
            if success:
                self._xplane_running = True
                logger.info("Initialilsed REST mapping")
            else:
                logger.info("Error initialising REST mapping")
        except Exception:
            if was_running:
                logger.warning("X-Plane is offline")
            self.__commands = {}
            self.__datarefs = {}

    def invalidate(self):
        """Forget the dataref and command IDs, which X-Plane hands out afresh
        each session, so the next request fetches them again"""
        self.__commands = {}
        self.__datarefs = {}
        self._xplane_running = False

    @property
    def online(self):
        return self._xplane_running

    async def _request(
        self,
        method: typing.Literal["get", "post", "patch"],
        *args,
        **kwargs,
    ) -> httpx.Response:
        if method == "get":
            client_method = self._client.get
        elif method == "post":
            client_method = self._client.post
        else:
            client_method = self._client.patch
        try:
            resp = await client_method(*args, **kwargs)
            return resp
        except httpx.ReadTimeout:
            logger.info("Timeout waiting for REST API")
            raise
        except Exception as err:
            logger.info(f"Error getting response from REST API {err}")
            raise

    async def _resolve(
        self,
        identifier: str,
        item_type: typing.Literal["dataref", "command"] = "dataref",
        should_raise: bool = False,
    ):
        if not self._xplane_running:
            await self.resolve_rest()
            if not self._xplane_running:
                logger.info("X-Plane REST API not available after retry")
                if should_raise:
                    raise KeyError("X-Plane REST API not available")
                return

        type_dict = self.__datarefs if item_type == "dataref" else self.__commands
        try:
            return type_dict[identifier]
        except KeyError:
            logger.info("X-Plane running but not all datrefs available yet")
            if should_raise:
                raise
            await self.resolve_rest()
            try:
                return type_dict[identifier]
            except Exception:
                logger.warning(
                    f"Could not resolve {item_type} {identifier} after retry"
                )
                return

    async def _call(
        self,
        identifier: str,
        item_type: typing.Literal["dataref", "command"],
        method: typing.Literal["get", "post", "patch"],
        path: str,
        **kwargs,
    ):
        """(resolved dataref or command ID, response) for a request on its ID,
        path holding {id}; a refused ID is taken as one from before an X-Plane
        restart, so the IDs are fetched again and the request tried once more.
        (None, None) when X-Plane is unreachable or the name unknown"""
        for attempt in range(2):
            resolved = await self._resolve(identifier, item_type)
            if not resolved:
                return None, None
            item_id = resolved["id"] if item_type == "dataref" else resolved
            try:
                resp = await self._request(
                    method, self._base_url + path.format(id=item_id), **kwargs
                )
            except Exception:
                self._xplane_running = False
                return None, None
            if resp.status_code == 200 or attempt:
                return resolved, resp
            logger.info(
                f"X-Plane refused {item_type} {identifier} ({resp.status_code}), "
                "fetching IDs again"
            )
            self.invalidate()

    async def get_dataref(self, dataref: str):
        dref, index = get_dref_and_index(dataref)
        extra_params = {}
        if index is not None:
            extra_params["index"] = index

        dref, resp = await self._call(
            dref, "dataref", "get", self._datarefs + "/{id}/value", params=extra_params
        )
        if resp is None:
            return
        if resp.status_code == 200:
            result = resp.json()["data"]
            if dref["type"] == "data":
                result = base64.b64decode(result).decode("ascii").replace("\x00", "")
            return result

    async def set_dataref(self, dataref: str, value: typing.Any):
        dref, index = get_dref_and_index(dataref)
        extra_params = {}
        if index is not None:
            extra_params["index"] = index

        if isinstance(value, str):
            value = base64.b64encode(value.encode()).decode()
        _, resp = await self._call(
            dref,
            "dataref",
            "patch",
            self._datarefs + "/{id}/value",
            json={"data": value},
            params=extra_params,
        )
        if resp is None:
            return
        if resp.status_code == 200:
            return True
        else:
            raise RuntimeError(f"{resp.status_code}: {resp.json()}")

    async def execute_command(self, command: str, duration: int = 0):
        _, resp = await self._call(
            command,
            "command",
            "post",
            "/command/{id}/activate",
            json={"duration": duration},
        )
        if resp is None:
            return
        if resp.status_code == 200:
            return True
        return False

    def set_subscribed_drefs(self, drefs: list[str]):
        drefs.sort()
        self._dref_cache = {key: None for key in drefs}

    def _get_dref_by_id_and_index(self, id: int, index: int = 0):
        dataref = None
        for dref, dref_details in self.__datarefs.items():
            if dref_details["id"] == id:
                dataref = dref

        if not dataref:
            logger.warning(f"No dref for id: {id} index: {index}")
            return
        matched_drefs = []
        for dref in self._dref_cache.keys():
            if dataref in dref:
                matched_drefs.append(dref)
        return matched_drefs[index]

    async def _subscribe(self):
        dref_by_root = {}
        for dref in self._dref_cache.keys():
            dref_and_opts = dref.split(",")
            match = re.search(r"\[(\d+)\]", dref_and_opts[0])
            if match:
                dref_key = re.sub(r"\[\d+\]", "", dref_and_opts[0])
                if dref_key not in dref_by_root:
                    dref_by_root[dref_key] = []
                dref_by_root[dref_key].append(int(match.group(1)))
            else:
                dref_by_root[dref_and_opts[0]] = []

        datarefs = []
        for dref, indexes in dref_by_root.items():
            resolved = await self._resolve(dref, should_raise=True)
            request = {"id": resolved["id"]}
            if indexes:
                request["index"] = indexes
            datarefs.append(request)

        message = json.dumps(
            {
                "req_id": 1234,
                "type": "dataref_subscribe_values",
                "params": {"datarefs": datarefs},
            }
        )
        await self._websocket.send(message)
        self._xplane_ready = True

    def _update_dref_cache(self, dref_key: str, value: int):
        dref_opts = dref_key.split(",")
        if len(dref_opts) > 1:
            value = round(value, int(dref_opts[1]))

        current_value = self._dref_cache[dref_key]
        changed = {}
        if current_value != value:
            self._dref_cache[dref_key] = value
            changed[dref_key] = value
            # print(dref_key, value)

        if changed:
            if self._on_drefs_changed:
                self._on_drefs_changed(changed)

    def _parse_socket_response(self, data: dict[str, typing.Any]):
        if data["type"] == "dataref_update_values":
            for id, values in data["data"].items():
                if isinstance(values, list):
                    for idx, value in enumerate(values):
                        dref_key = self._get_dref_by_id_and_index(int(id), idx)
                        self._update_dref_cache(dref_key, value)

                else:
                    dref_key = self._get_dref_by_id_and_index(int(id))
                    self._update_dref_cache(dref_key, values)

    async def socket_client(self):
        url = self._base_url.replace("http://", "ws://")
        logger.info("Starting socket client")
        async for websocket in connect(url):
            try:
                logger.info("Websocket connected")
                self._websocket = websocket
                while not self._xplane_ready:
                    try:
                        await self.resolve_rest()
                        await self._subscribe()
                    except KeyError:
                        await asyncio.sleep(5)
                        logger.info("Waiting for subscribe retry")

                while self._websocket_running:
                    message = await websocket.recv()
                    self._parse_socket_response(json.loads(message))
                    await asyncio.sleep(0)
            except websockets.exceptions.ConnectionClosed:
                logger.warning("Reconnecting to socket")
                self.__datarefs = {}
                self.__commands = {}
                self._xplane_running = False
                self._xplane_ready = False
                continue

    def get_dref_value(self, dref: str | list[str]):
        if isinstance(dref, list):
            return [self._dref_cache.get(d) for d in dref]
        return self._dref_cache.get(dref)

    async def clear_scratchpad(self) -> bool:
        """True when every key press was accepted"""
        current = await self.get_dataref("AirbusFBW/MCDU1spw")
        if current is None:
            logger.warning("Could not read the MCDU scratchpad")
            return False
        accepted = True
        for _ in range(len(current)):
            accepted &= bool(await self.execute_command(BUTTON_MAP["CLR"]))
        return accepted

    async def write_scratchpad(self, text: str) -> bool:
        """True when every key press was accepted"""
        accepted = await self.clear_scratchpad()
        for char in text:
            command = CHARACTER_MAP.get(char, CHARACTER_MAP["KEY"] + char)
            accepted &= bool(await self.execute_command(command))
        return accepted

    async def press_button(self, button: str) -> bool:
        """True when the press was accepted"""
        for buttons in (LRMAP, NAV_MAP, BUTTON_MAP):
            if button in buttons:
                return bool(await self.execute_command(buttons[button]))

        logger.warning(f"Could not find button `{button}`")
        return False

    async def read_display(self, color: str = "b") -> list[str | None]:
        lines = []
        for dataref in CONTENT:
            lines.append(await self.get_dataref(dataref + color))

        # print(lines)
        return lines

    async def find_row_in_display(
        self,
        text: str,
        color: str = "b",
        secondary: str | None = None,
        direction: typing.Literal["UP", "DOWN"] = "UP",
        iterate: bool = True,
        timeout: float = 5,
        side: typing.Literal["L", "R"] | None = None,
    ) -> int | None:
        """Row holding text; side "L" or "R" matches only that column's entry"""
        start_time = time.time()
        found = False
        last_lines = []
        while not found:
            lines = await self.read_display(color=color)
            if secondary is not None:
                secondary_lines = await self.read_display(color=secondary)
                for i, secondary_line in enumerate(secondary_lines):
                    lines[i] += secondary_line
            if lines == last_lines:
                return
            for line_id, line in enumerate(lines):
                # print(line_id, line, text, text in line)
                if side is None:
                    matched = text in line
                else:
                    words = line.split()
                    word = (words[0] if side == "L" else words[-1]) if words else ""
                    # Selection arrows sit next to the entry, ignore them
                    matched = re.sub(r"[^A-Z0-9-]", "", word) == text
                if matched:
                    found = True
                    return line_id

            if not iterate:
                return
            await self.press_button(direction)
            last_lines = lines
            # print("iterate")
            # await asyncio.sleep(0.5)
            if (time.time() - start_time) > timeout:
                logger.warning(f"Timeout searching for `{text}`")
                return

    async def shutdown(self):
        await self._client.aclose()
        logger.info("REST: Shutdown")


if __name__ == "__main__":

    def on_drefs_changed(drefs: dict[str, float]):
        print("drefs", drefs)

    rest = REST(on_drefs_changed=on_drefs_changed)
    # rest.clear_scratchpad()
    # rest.write_scratchpad("LOWS/LSGG")
    # rest.press_button("1R")
    loop = asyncio.new_event_loop()

    async def moo():
        await rest._init()
        rest.set_subscribed_drefs(
            [
                "sim/cockpit/autopilot/heading_mag",
                "AirbusFBW/BrakeTemperatureArray[1],0",
                "AirbusFBW/BrakeTemperatureArray[0],0",
                "sim/time/zulu_time_sec,0",
            ]
        )
        loop.create_task(rest.socket_client())
        # value = await rest.get_dataref("sim/time/zulu_time_sec")
        # print(value)
        # await rest.set_dataref("toliss_airbus/performance/VR", 145)
        # value = await rest.get_dataref("toliss_airbus/init/ZFW")
        # value = await rest.get_dataref("sim/flightmodel/weight/m_total")
        # value = await rest.get_dataref("sim/flightmodel2/misc/cg_offset_z")
        # value = await rest.get_dataref("sim/flightmodel2/misc/cg_offset_z_mac")
        value = await rest.get_dataref("AirbusFBW/MCDU1spw")
        print(value, value is None)
        while 1:
            await asyncio.sleep(1)

    loop.run_until_complete(moo())
