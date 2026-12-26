"""--remote with --replay: a mock X-Plane playing a --log capture to the ESP32
shaker. It multicasts X-Plane's beacon so the device finds it, answers the
device's RREF subscriptions at their rates and sends a CsvSource's values,
so the capture runs through the device's own UDP client. X-Plane must not be
running: the device follows whichever beacon it hears first."""

import asyncio
import logging
import platform
import socket
import struct
import time
from pathlib import Path

from .beacon import MCAST_GRP
from .beacon import MCAST_PORT
from .log import PAUSED_KEY
from .log import CsvSource

logger = logging.getLogger(__name__)

BEACON_S = 1.0
# X-Plane 12's beacon: version 1.2, host 1 (X-Plane), role 1 (master)
BEACON_VERSION = 120000
# Sent per subscription at this rate when the request asks for less
MIN_RATE = 1
# (index, float) pairs per reply, under a 1500-byte MTU
PAIRS_PER_PACKET = 180
# Longest wait between sender passes, s
MAX_SLEEP_S = 0.05
# A seek holds sim/time/paused at 1 this long: the device has no reset, so
# edges from the jump land while it is muted and are dropped
SEEK_HOLD_S = 0.5
# xplane_client's keep-alive subscription; not in captures
HEARTBEAT = "sim/time/total_running_time_sec"
# No subscription by then: the device is likely still on another sim
NO_DEVICE_HINT_S = 10.0


def beacon_packet(port: int) -> bytes:
    name = platform.node().encode("utf-8")[:500] or b"mocksim"
    return (
        b"BECN\x00"
        + struct.pack("<BBiiIH", 1, 2, 1, BEACON_VERSION, 1, port)
        + name
        + b"\x00"
    )


def parse_request(data: bytes) -> tuple[int, int, str] | None:
    """(rate, index, dataref) of an RREF subscription, else None"""
    if data[:4] != b"RREF" or len(data) < 13:
        return None
    rate, index = struct.unpack("<ii", data[5:13])
    name = data[13:413].split(b"\x00", 1)[0].decode("utf-8", "replace")
    return rate, index, name


class _Slot:
    __slots__ = ("name", "period", "due")

    def __init__(self, name: str, rate: int):
        self.name = name
        self.period = 1.0 / max(rate, MIN_RATE)
        self.due = 0.0


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, sim: "MockSim"):
        self.sim = sim

    def datagram_received(self, data, addr):
        self.sim.on_request(data, addr)

    def error_received(self, exc):
        logger.warning(f"Mock sim UDP error: {exc}")


class MockSim:
    """Plays a capture to every device that subscribes. Replay controls
    (seek, pause, t) are the CsvSource's; playback starts with the first
    subscription so the capture's start isn't missed."""

    def __init__(self, path: Path, loop: bool = False):
        self.values: dict[str, float] = {}
        self.source = CsvSource(
            path,
            on_drefs_changed=self.values.update,
            loop=loop,
            on_reset=self._on_reset,
        )
        # (device address, index) → subscription
        self.slots: dict[tuple[tuple[str, int], int], _Slot] = {}
        self.devices: set[tuple[str, int]] = set()
        self.transport = None
        self.port = 0
        self._subscribed = asyncio.Event()
        self._hold_until = 0.0
        self._start = time.monotonic()

    # Replay controls, as CsvSource's

    @property
    def t(self) -> float:
        return self.source.t

    @property
    def duration(self) -> float:
        return self.source.duration

    @property
    def paused(self) -> bool:
        return self.source.paused

    def seek(self, t: float):
        self.source.seek(t)

    def flight(self) -> str:
        return self.source.flight()

    def toggle_pause(self):
        self.source.toggle_pause()

    def _on_reset(self):
        self._hold_until = time.monotonic() + SEEK_HOLD_S
        # The paused value and the jump go out together
        for slot in self.slots.values():
            slot.due = 0.0

    # Subscriptions

    def on_request(self, data: bytes, addr: tuple[str, int]):
        request = parse_request(data)
        if request is None:
            return
        rate, index, name = request
        key = (addr, index)
        if rate <= 0:
            self.slots.pop(key, None)
            return
        if addr not in self.devices:
            self.devices.add(addr)
            logger.info(f"Device {addr[0]}:{addr[1]} subscribing")
        slot = self.slots.get(key)
        if slot is None or slot.name != name:
            self.slots[key] = _Slot(name, rate)
        else:
            slot.period = 1.0 / max(rate, MIN_RATE)
        self._subscribed.set()

    def _value(self, name: str, now: float) -> float:
        if name == HEARTBEAT:
            return now - self._start
        if name == PAUSED_KEY and now < self._hold_until:
            return 1.0
        return self.values.get(name, 0.0)

    def _send_due(self, now: float) -> float:
        """Send every due value; returns the time of the next one"""
        by_device: dict[tuple[str, int], list[tuple[int, float]]] = {}
        next_due = now + MAX_SLEEP_S
        for (addr, index), slot in self.slots.items():
            if slot.due <= now:
                by_device.setdefault(addr, []).append(
                    (index, self._value(slot.name, now))
                )
                slot.due = max(slot.due + slot.period, now)
            next_due = min(next_due, slot.due)
        for addr, pairs in by_device.items():
            for i in range(0, len(pairs), PAIRS_PER_PACKET):
                chunk = pairs[i : i + PAIRS_PER_PACKET]
                self.transport.sendto(
                    b"RREF," + b"".join(struct.pack("<if", *p) for p in chunk), addr
                )
        return next_due

    # Tasks

    async def _beacon(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        sock.setblocking(False)
        packet = beacon_packet(self.port)
        try:
            while True:
                try:
                    sock.sendto(packet, (MCAST_GRP, MCAST_PORT))
                except OSError as e:
                    logger.warning(f"Beacon not sent: {e}")
                await asyncio.sleep(BEACON_S)
        finally:
            sock.close()

    async def _sender(self):
        while True:
            now = time.monotonic()
            await asyncio.sleep(max(self._send_due(now) - time.monotonic(), 0.0))

    async def _hint(self):
        await asyncio.sleep(NO_DEVICE_HINT_S)
        if not self._subscribed.is_set():
            logger.warning(
                "No device has subscribed yet; quit X-Plane, then reboot the device "
                "or wait 30 s for it to look for a beacon again"
            )

    async def run(self):
        """Returns when the capture ends, unless looping"""
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(
            lambda: _Protocol(self),
            # The device subscribes over the LAN
            local_addr=("0.0.0.0", 0),  # noqa: S104
        )
        self.port = self.transport.get_extra_info("sockname")[1]
        logger.info(
            f"Mock X-Plane on UDP {self.port}, beaconing on {MCAST_GRP}:{MCAST_PORT}"
        )
        tasks = [asyncio.create_task(self._beacon()), asyncio.create_task(self._hint())]
        try:
            await self._subscribed.wait()
            tasks.append(asyncio.create_task(self._sender()))
            await self.source.socket_client()
        finally:
            for task in tasks:
                task.cancel()
            self.transport.close()
