"""X-Plane UDP dataref subscriptions (RREF)"""

import asyncio
import logging
import struct
import time
from typing import Callable

from .beacon import find_xplane

logger = logging.getLogger(__name__)

# How often the online/offline state is checked
POLL_S = 0.25
# Subscription requests go out in small paced batches: a burst of 100+
# loses requests
BATCH = 10
BATCH_GAP_S = 0.02


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, on_packet: Callable[[bytes], None]):
        self._on_packet = on_packet

    def datagram_received(self, data, addr):
        self._on_packet(data)

    def error_received(self, exc):
        logger.warning(f"UDP error: {exc}")


def parse_key(key: str) -> tuple[str, int | None, int | None]:
    """ "name[idx],precision,hz" → (name[idx], precision, hz)"""
    name, *opts = key.split(",")
    precision = int(opts[0]) if opts and opts[0] != "" else None
    rate = int(opts[1]) if len(opts) > 1 else None
    return name, precision, rate


def rref_request(name: str, rate: int, index: int) -> bytes:
    return struct.pack("<4sxii400s", b"RREF", rate, index, name.encode("utf-8"))


def parse_rref(data: bytes) -> list[tuple[int, float]]:
    """(index, value) pairs of an RREF reply; anything else gives []"""
    if data[:4] != b"RREF":
        return []
    payload = data[5:]
    payload = payload[: len(payload) // 8 * 8]
    return list(struct.iter_unpack("<if", payload))


class UDP:
    """Subscribes to datarefs, each at its own rate, and reports changed
    values. Resubscribes while X-Plane is silent so a sim restart recovers."""

    def __init__(
        self,
        host: str | None = None,
        port: int = 49000,
        stale_s: float = 2,
        default_rate: int = 5,
        on_drefs_changed: Callable[[dict], None] | None = None,
        on_online: Callable[[], None] | None = None,
        on_offline: Callable[[], None] | None = None,
    ):
        # No host: found from X-Plane's beacon, again whenever it goes silent
        self.discover = not host
        self._address = (host, port) if host else None
        self.stale_s = stale_s
        self.default_rate = default_rate
        self._on_drefs_changed = on_drefs_changed
        self._on_online = on_online
        self._on_offline = on_offline
        self._transport = None
        self._running = True
        self._last_packet = 0.0
        # Keys as given, e.g. "sim/time/paused,0,5", in RREF index order
        self._drefs: list[str] = []
        self._precision: list[int | None] = []
        self._cache: dict[str, float | None] = {}
        # Values received per key, changed or not, for measured rates
        self.received: dict[str, int] = {}

    async def _ensure_transport(self):
        if self._transport is None:
            loop = asyncio.get_running_loop()
            self._transport, _ = await loop.create_datagram_endpoint(
                lambda: _Protocol(self.on_packet),
                # The sim may be on another machine
                local_addr=("0.0.0.0", 0),  # noqa: S104
            )

    def send(self, msg: bytes):
        if self._address is not None:
            self._transport.sendto(msg, self._address)

    @property
    def address(self) -> tuple[str, int] | None:
        return self._address

    async def _discover(self):
        try:
            found = await asyncio.to_thread(find_xplane, self.stale_s)
        except OSError as e:
            logger.warning(f"Beacon listen failed ({e}); set xplane.host or --host")
            await asyncio.sleep(self.stale_s)
            return
        if found and found != self._address:
            logger.info(f"X-Plane beacon: {found[0]}:{found[1]}")
            self._address = found
        elif not found and self._address is None:
            logger.info("Waiting for X-Plane's beacon")

    @property
    def online(self) -> bool:
        return time.monotonic() - self._last_packet < self.stale_s

    @property
    def drefs(self) -> list[str]:
        return list(self._drefs)

    def set_subscribed_drefs(self, drefs: list[str]):
        self._drefs = sorted(set(drefs))
        self._precision = [parse_key(k)[1] for k in self._drefs]
        self._cache = {k: None for k in self._drefs}
        self.received = {k: 0 for k in self._drefs}

    def get(self, key: str):
        return self._cache.get(key)

    def subscription_packets(
        self, frequency: int | None = None, keys: list[str] | None = None
    ) -> list[bytes]:
        """RREF requests at each key's own rate, or at `frequency` for all;
        0 unsubscribes. `keys` limits them to those keys."""
        packets = []
        wanted = None if keys is None else set(keys)
        for index, key in enumerate(self._drefs):
            if wanted is not None and key not in wanted:
                continue
            name, _, rate = parse_key(key)
            if frequency is not None:
                rate = frequency
            elif rate is None:
                rate = self.default_rate
            packets.append(rref_request(name, rate, index))
        return packets

    async def _send_subscriptions(
        self, frequency: int | None = None, keys: list[str] | None = None
    ):
        packets = self.subscription_packets(frequency, keys)
        for i in range(0, len(packets), BATCH):
            for p in packets[i : i + BATCH]:
                self.send(p)
            await asyncio.sleep(BATCH_GAP_S)

    def silent_keys(self) -> list[str]:
        """Subscribed keys that have sent nothing yet"""
        return [k for k, n in self.received.items() if n == 0]

    def on_packet(self, data: bytes):
        values = parse_rref(data)
        if not values:
            return
        self._last_packet = time.monotonic()
        changed = {}
        for index, value in values:
            if not 0 <= index < len(self._drefs):
                continue
            key = self._drefs[index]
            self.received[key] += 1
            precision = self._precision[index]
            if precision is not None:
                value = round(value, precision)
            if self._cache[key] != value:
                self._cache[key] = value
                changed[key] = value
        if changed and self._on_drefs_changed:
            self._on_drefs_changed(changed)

    async def socket_client(self):
        """Watch online state. Resends every subscription every stale_s
        while X-Plane is silent, and, while online, the ones that have sent
        nothing yet, as requests can be lost"""
        await self._ensure_transport()
        logger.info(f"Subscribing to {len(self._drefs)} datarefs over UDP")
        was_online = False
        last_sent = 0.0
        reported_silent = None
        while self._running:
            online = self.online
            if online and not was_online:
                logger.info("X-Plane UDP connected")
                if self._on_online:
                    self._on_online()
            elif not online and was_online:
                logger.warning("X-Plane UDP is offline")
                if self._on_offline:
                    self._on_offline()
            due = time.monotonic() - last_sent >= self.stale_s
            if not online and due:
                if self.discover:
                    await self._discover()
                await self._send_subscriptions()
                last_sent = time.monotonic()
            elif online and due and (silent := self.silent_keys()):
                if len(silent) != reported_silent:
                    logger.info(
                        f"Resubscribing {len(silent)} datarefs with no data yet"
                    )
                    reported_silent = len(silent)
                await self._send_subscriptions(keys=silent)
                last_sent = time.monotonic()
            was_online = online
            await asyncio.sleep(POLL_S)

    async def shutdown(self):
        self._running = False
        if self._transport is not None:
            # Frequency 0 stops X-Plane sending
            await self._send_subscriptions(0)
            self._transport.close()
            self._transport = None
        logger.info("UDP: Shutdown")
