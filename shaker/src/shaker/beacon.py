"""X-Plane discovery from its multicast beacon (BECN)"""

import logging
import platform
import socket
import struct
import time

logger = logging.getLogger(__name__)

MCAST_GRP = "239.255.1.1"
MCAST_PORT = 49707


def parse_beacon(packet: bytes, sender_ip: str) -> tuple[str, int] | None:
    """(ip, UDP port) from an X-Plane master's beacon, else None"""
    if packet[:5] != b"BECN\x00" or len(packet) < 21:
        return None
    major, minor, host_id, _version, _role, port = struct.unpack(
        "<BBiiIH", packet[5:21]
    )
    # host_id 1 = X-Plane (not PlaneMaker)
    if (major, minor, host_id) != (1, 2, 1):
        return None
    return sender_ip, port


def find_xplane(wait_s: float) -> tuple[str, int] | None:
    """Listen up to wait_s for a beacon; None if none arrived"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            # Other tools may be listening for the beacon too
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.bind(("" if platform.system() == "Windows" else MCAST_GRP, MCAST_PORT))
        mreq = struct.pack("=4sl", socket.inet_aton(MCAST_GRP), socket.INADDR_ANY)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        end = time.monotonic() + wait_s
        while (left := end - time.monotonic()) > 0:
            sock.settimeout(left)
            packet, sender = sock.recvfrom(2048)
            found = parse_beacon(packet, sender[0])
            if found:
                return found
        return None
    except socket.timeout:
        return None
    finally:
        sock.close()
