"""The landings review: the faults that came up in more than one of several
landings, from their debriefs."""

from collections import Counter
from statistics import median
from typing import NotRequired
from typing import TypedDict

from .debrief import FAULTS
from .debrief import DebriefItem
from .debrief import Grade
from .debrief import fmt
from .debrief import signed


class ReviewedLanding(TypedDict):
    # Flight id
    id: int
    label: str
    debrief: list[DebriefItem]


class FaultLanding(TypedDict):
    """A landing a fault was seen in"""

    id: int
    label: str
    # Seconds into its replay
    t: float
    flown: str


class Fault(TypedDict):
    """A fault with the landings it was seen in"""

    key: str
    # Key of FAULTS, and its wording
    fault: str
    text: str
    check: str
    target: str
    tip: str | None
    grade: Grade
    landings: list[FaultLanding]
    # Seen in count of the landings checked; added once all are counted
    count: NotRequired[int]
    of: NotRequired[int]
    typical: NotRequired[str | None]


class LandingsReview(TypedDict):
    # How many landings were read
    landings: int
    faults: list[Fault]


RANK = {"ok": 0, "warn": 1, "bad": 2}
# Each check's measure as the review shows it, and the faults it measures;
# None for all of the check's faults
MEASURES = {
    "final": (lambda v: f"{fmt(v)} fpm", {"sink"}),
    "flare": (lambda v: f"{fmt(v)} ft", {"flared high", "flared late"}),
    "retard": (lambda v: f"{fmt(v)} ft", {"idle early", "idle late"}),
    "td_sink": (lambda v: f"{fmt(v)} fpm", None),
    "td_g": (lambda v: f"{fmt(v, 2)} g", None),
    "td_pitch": (lambda v: f"{signed(v, 1)}°", None),
    "td_point": (lambda v: f"{fmt(v)} m", None),
    "centreline": (lambda v: f"{fmt(abs(v), 1)} m", None),
    "crab": (lambda v: f"{fmt(v, 1)}°", None),
    "nose": (lambda v: f"{fmt(v, 1)} s", {"nose quick"}),
    "reverse": (lambda v: f"{fmt(v, 1)} s", None),
    "reverse_70": (lambda v: f"{fmt(v)} kt", None),
}
# Checks whose tip quotes one landing's figures or wind, so the review leaves it out
OWN_FIGURES = {"gate_1000", "gate_500", "final", "td_point"}
# Checks listed only when they fail, counted against the landings that touched down
ONLY_WHEN_MISSED = {"bounce": "td_sink"}


def review(landings: list[ReviewedLanding]) -> LandingsReview:
    """landings, newest first, each {id, label, debrief} with debrief the
    replay's checks. Gives the faults seen in more than one landing (in any,
    for a single landing), the most common share first, each {key, fault,
    text, check, target, tip, grade, count, of, typical, landings} with a
    landing {id, label, t, flown}"""
    n = len(landings)
    least = 2 if n > 1 else 1
    found: dict[tuple[str, str], Fault] = {}
    checked: Counter[str] = Counter()
    values: dict[tuple[str, str], list[float]] = {}
    for landing in landings:
        for it in landing["debrief"]:
            if it["grade"] is None:
                continue
            checked[it["key"]] += 1
            for fault in it["faults"]:
                # The target and tip are the newest landing's, as landings come newest first
                row = found.setdefault(
                    (it["key"], fault),
                    {
                        "key": it["key"],
                        "fault": fault,
                        "text": FAULTS.get(fault, fault),
                        "check": it["title"],
                        "target": it["target"],
                        "tip": None if it["key"] in OWN_FIGURES else it["tip"],
                        "grade": "ok",
                        "landings": [],
                    },
                )
                row["landings"].append(
                    {
                        "id": landing["id"],
                        "label": landing["label"],
                        "t": it["t"],
                        "flown": it["flown"],
                    }
                )
                if it["value"] is not None:
                    values.setdefault((it["key"], fault), []).append(it["value"])
                if RANK[it["grade"]] > RANK[row["grade"]]:
                    row["grade"] = it["grade"]
    faults = []
    for k, row in found.items():
        count = len(row["landings"])
        if count < least:
            continue
        show, measured = MEASURES.get(row["key"], (None, None))
        if measured is not None and row["fault"] not in measured:
            show = None
        row.update(
            count=count,
            of=checked[ONLY_WHEN_MISSED.get(row["key"], row["key"])],
            typical=show(median(values[k])) if show and values.get(k) else None,
        )
        faults.append(row)
    faults.sort(
        key=lambda r: (-r["count"] / max(1, r["of"]), -RANK[r["grade"]], -r["count"])
    )
    return {"landings": n, "faults": faults}
