"""The MAC length, measured from the CG moving in both m and % MAC as fuel
changes, to turn positions in m into % MAC"""

import logging

logger = logging.getLogger(__name__)

# The CG has to move this far, % MAC, to measure the MAC length from it
MAC_SAMPLE_PCT = 0.2
# MAC lengths outside this are taken as a bad measurement, m
MAC_RANGE_M = (1.0, 10.0)


class MacLength:
    def __init__(self):
        # Metres per % MAC once measured, and the CG it is measured from
        self.m_per_pct: float | None = None
        self._sample: tuple[float, float] | None = None

    def update(self, mac: float | None, z: float | None):
        """Sample the CG, % MAC and m; the length is kept once measured"""
        if mac is None or z is None:
            return
        if self._sample is None:
            self._sample = (z, mac)
            return
        z0, mac0 = self._sample
        if abs(mac - mac0) < MAC_SAMPLE_PCT:
            return
        m_per_pct = (z - z0) / (mac - mac0)
        self._sample = (z, mac)
        if MAC_RANGE_M[0] <= abs(m_per_pct * 100) <= MAC_RANGE_M[1]:
            self.m_per_pct = m_per_pct
            logger.info(f"MAC length measured as {abs(m_per_pct * 100):.2f} m")
        else:
            logger.info(
                f"MAC: rejected {abs(m_per_pct * 100):.2f} m, CG {mac0}% -> {mac}% "
                f"MAC, {z0} -> {z} m"
            )

    def to_mac(self, z: float | None, mac: float | None, cg_z: float | None):
        """% MAC of a position z, m, from the CG at mac % MAC and cg_z m; None
        until the length is measured"""
        if None in (mac, cg_z, z) or not self.m_per_pct:
            return None
        return mac + (z - cg_z) / self.m_per_pct
