"""Stabilised approach gates and Airbus's limits for them

Limits: Airbus Flight Operations Briefing Note "Flying Stabilized
Approaches", Table 4, with VAPP taken as VLS + 5 kt as its footnote says,
and FSF ALAR Briefing Note 7.1 for the gates and landing configuration.
"""

from dataclasses import dataclass

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from ..core.database import Base

# Gate heights above airport elevation, ft: IMC, then VMC
GATES_FT = (1000, 500)
# Speed band around VAPP, kt
VAPP_BELOW_KT = 5
VAPP_ABOVE_KT = 10
MAX_SINK_FPM = 1000
MAX_BANK_DEG = 7
# ILS deviations, dots
MAX_GS_DOTS = 1
MAX_LOC_DOTS = 0.25
# FlapLeverRatio × 4 by its lever position name
FLAP_NAMES = {0: "0", 1: "1", 2: "2", 3: "3", 4: "FULL"}


class Gate(Base):
    """The aircraft as it passed a gate; None for what the sim didn't send"""

    __tablename__ = "approach_gates"

    flight_id: Mapped[int] = mapped_column(
        ForeignKey("flights.id", ondelete="CASCADE"),
        primary_key=True,
        init=False,
        repr=False,
    )
    approach: Mapped[int] = mapped_column(
        primary_key=True, comment="1, then 2 after a go-around, ..."
    )
    gate_ft: Mapped[int] = mapped_column(primary_key=True)
    z: Mapped[float | None] = mapped_column(
        default=None, comment="Sim zulu seconds of the day"
    )
    airport: Mapped[str | None] = mapped_column(default=None)
    runway: Mapped[str | None] = mapped_column(default=None)
    landing_conf: Mapped[str | None] = mapped_column(
        default=None, comment="Planned landing config, 3 or FULL"
    )
    height_ft: Mapped[float | None] = mapped_column(
        default=None, comment="Above airport elevation, as measured at the sample"
    )
    agl_ft: Mapped[float | None] = mapped_column(default=None)
    ias_kt: Mapped[float | None] = mapped_column(default=None)
    vapp_kt: Mapped[float | None] = mapped_column(default=None)
    vls_kt: Mapped[float | None] = mapped_column(default=None)
    vs_fpm: Mapped[float | None] = mapped_column(default=None)
    flap_lever: Mapped[float | None] = mapped_column(default=None)
    gear_down: Mapped[bool | None] = mapped_column(default=None)
    gear_lever_down: Mapped[bool | None] = mapped_column(default=None)
    bank_deg: Mapped[float | None] = mapped_column(default=None)
    gs_dev_dots: Mapped[float | None] = mapped_column(
        default=None, comment="None off an ILS"
    )
    loc_dev_dots: Mapped[float | None] = mapped_column(
        default=None, comment="None off an ILS"
    )
    stable: Mapped[bool | None] = mapped_column(
        default=None, comment="Worked out once when recorded"
    )


@dataclass(frozen=True)
class Check:
    name: str
    value: str
    # None when not checked, as its value is missing
    ok: bool | None
    # Short reason it failed, for the landing line
    failure: str = ""


def _flaps(gate: Gate) -> Check:
    planned = gate.landing_conf or "FULL"
    if gate.flap_lever is None:
        return Check("Flaps", "-", None)
    position = round(gate.flap_lever * 4)
    name = FLAP_NAMES.get(position, str(position))
    expected = 3 if planned == "3" else 4
    return Check(
        "Flaps", f"{name} (planned {planned})", position == expected, f"flaps {name}"
    )


def _gear(gate: Gate) -> Check:
    if gate.gear_down is None:
        return Check("Gear", "-", None)
    down = gate.gear_down and gate.gear_lever_down is not False
    return Check(
        "Gear", "down and locked" if down else "not down", down, "gear not down"
    )


def _speed(gate: Gate) -> Check:
    if gate.ias_kt is None:
        return Check("Speed", "-", None)
    if gate.vapp_kt is None:
        return Check("Speed", f"{gate.ias_kt:.0f} kt (no VAPP)", None)
    diff = round(gate.ias_kt - gate.vapp_kt)
    ok = -VAPP_BELOW_KT <= diff <= VAPP_ABOVE_KT
    value = f"{gate.ias_kt:.0f} kt (VAPP {gate.vapp_kt:.0f}, {diff:+d})"
    return Check("Speed", value, ok, f"{diff:+d} kt")


def _sink(gate: Gate) -> Check:
    if gate.vs_fpm is None:
        return Check("Sink", "-", None)
    sink = round(-gate.vs_fpm)
    return Check("Sink", f"{sink} fpm", sink <= MAX_SINK_FPM, f"sink {sink} fpm")


def _bank(gate: Gate) -> Check:
    if gate.bank_deg is None:
        return Check("Bank", "-", None)
    bank = round(abs(gate.bank_deg))
    return Check("Bank", f"{bank}°", bank <= MAX_BANK_DEG, f"bank {bank}°")


def _deviation(name: str, short: str, dots: float | None, limit: float) -> Check:
    if dots is None:
        return Check(name, "-", None)
    return Check(
        name, f"{dots:+.2f} dot", abs(dots) <= limit, f"{short} {abs(dots):.2f} dot"
    )


def checks(gate: Gate) -> list[Check]:
    """Each check against its limit, in the order the gate shows them"""
    return [
        _flaps(gate),
        _gear(gate),
        _speed(gate),
        _sink(gate),
        _bank(gate),
        _deviation("Glide path", "G/S", gate.gs_dev_dots, MAX_GS_DOTS),
        _deviation("Localizer", "LOC", gate.loc_dev_dots, MAX_LOC_DOTS),
    ]


def stable(gate: Gate) -> bool:
    """No check failed; a check whose value is missing doesn't count"""
    return all(c.ok is not False for c in checks(gate))


def failures(gate: Gate) -> list[Check]:
    return [c for c in checks(gate) if c.ok is False]


def first_failure(gates: list[Gate]) -> tuple[Gate, Check] | None:
    """The highest unstable gate and its first failed check"""
    for gate in sorted(gates, key=lambda g: -g.gate_ft):
        failed = failures(gate)
        if not gate.stable and failed:
            return gate, failed[0]
    return None
