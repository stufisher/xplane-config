"""Approach gates as the landing line, landing popup and flight log show them"""

from html import escape

from ..log.store import Gate
from ..ui.style import ECAM_CYAN
from ..ui.style import PART_COLOURS
from .gate import checks
from .gate import failures
from .gate import first_failure

GOOD = PART_COLOURS["good"]
FAIR = PART_COLOURS["fair"]


def _span(text: str, colour: str) -> str:
    return f'<span style="color: {colour}">{text}</span>'


def _ordered(gates: list[Gate]) -> list[Gate]:
    return sorted(gates, key=lambda g: (g.approach, -g.gate_ft))


def approach_live_html(approach: int, gates: list[Gate]) -> str:
    """The line while flying the approach: each gate passed, ticked or with
    its first failed check, or waiting for the first after a go-around"""
    label = "APPR" if approach == 1 else f"APPR {approach}"
    parts = [f'<b style="color: {ECAM_CYAN}">{label}</b>']
    if not gates:
        parts.append(_span("waiting for 1000 ft", "grey"))
    for gate in _ordered(gates):
        if gate.stable:
            parts.append(_span(f"✓ {gate.gate_ft} ft", GOOD))
        else:
            failed = failures(gate)
            reason = f" {escape(failed[0].failure)}" if failed else ""
            parts.append(_span(f"! {gate.gate_ft} ft{reason}", FAIR))
    return " ".join(parts)


def approach_part(gates: list[Gate]) -> str | None:
    """The landing line's part for the last approach: stable, or the first
    gate that wasn't and why; None without gates"""
    if not gates:
        return None
    found = first_failure(gates)
    if all(g.stable for g in gates) or not found:
        return _span("Stable", GOOD)
    gate, check = found
    return _span(f"Unstable {gate.gate_ft} ft: {escape(check.failure)}", FAIR)


def _summary(gate: Gate) -> str:
    """Flaps, gear, speed and sink when stable, else the failed checks"""
    if gate.stable:
        shown = {"Flaps", "Gear", "Speed", "Sink"}
        return ", ".join(
            f"{c.name} {c.value}" for c in checks(gate) if c.name in shown and c.ok
        )
    return ", ".join(f"{c.name} {c.value}" for c in failures(gate))


def _short_summary(gate: Gate) -> str:
    """e.g. "FULL, gear down, +4 kt, 760 fpm" when stable, else the failed
    checks' reasons"""
    if not gate.stable:
        return ", ".join(c.failure for c in failures(gate))
    by_name = {c.name: c for c in checks(gate)}
    parts = []
    if by_name["Flaps"].ok:
        parts.append(by_name["Flaps"].value.split(" ")[0])
    if by_name["Gear"].ok:
        parts.append("gear down")
    if by_name["Speed"].ok:
        parts.append(by_name["Speed"].failure)
    if by_name["Sink"].ok:
        parts.append(by_name["Sink"].value)
    return ", ".join(parts)


def gates_html(gates: list[Gate], compact: bool = False) -> str:
    """One row per gate, each approach after a go-around numbered; compact
    gives short reasons and leaves out the height, for the landing popup"""
    cell = 'style="padding: 2px 8px"'
    numbered = len({g.approach for g in gates}) > 1
    rows = []
    for gate in _ordered(gates):
        name = f"{gate.gate_ft} ft"
        if numbered:
            name = f"APPR {gate.approach} · {name}"
        verdict = (
            _span("<b>Stable</b>", GOOD)
            if gate.stable
            else _span("<b>Not stable</b>", FAIR)
        )
        where = (
            f"{gate.height_ft:.0f} ft above {gate.airport}"
            if gate.height_ft is not None
            else ""
        )
        rows.append(
            f"<tr><td {cell}>{name}</td><td {cell}>{verdict}</td>"
            f"<td {cell}>{escape(_short_summary(gate) if compact else _summary(gate))}</td>"
        )
        if not compact:
            rows[-1] += (
                f'<td style="padding: 2px 8px; color: grey">{escape(where)}</td>'
            )
        rows[-1] += "</tr>"
    return f"<table>{''.join(rows)}</table>"


def approach_detail_html(gates: list[Gate]) -> str:
    """The landing popup's approach section; empty without gates"""
    if not gates:
        return ""
    return (
        f'<div style="margin-top: 8px; color: {ECAM_CYAN}; font-weight: 500">Approach</div>'
        f"{gates_html(gates, compact=True)}"
    )
