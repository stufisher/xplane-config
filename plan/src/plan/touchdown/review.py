"""The landings review: the faults that came up in more than one of several
landings, from the gates and checks in the flight log."""

from collections import Counter
from statistics import median
from typing import NotRequired
from typing import TypedDict

from ..log.store import LandingCheck
from . import debrief_text
from .debrief import Check
from .debrief import Grade
from .debrief_text import FAULTS
from .debrief_text import TIPS
from .debrief_text import TITLES
from .debrief_text import fmt
from .debrief_text import signed


class ReviewedLanding(TypedDict):
    # Flight id
    id: int
    label: str
    # The approach's saved gates, then the landing's checks
    checks: list[Check | LandingCheck]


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


# The measure each check's typical value is of, how it's shown, and the
# faults it measures; None for all of the check's faults
MEASURES = {
    "final": ("sink_fpm", lambda v: f"{fmt(v)} fpm", {"sink"}),
    "flare": ("height_ft", lambda v: f"{fmt(v)} ft", {"flared high", "flared late"}),
    "retard": ("height_ft", lambda v: f"{fmt(v)} ft", {"idle early", "idle late"}),
    "td_sink": ("sink_fpm", lambda v: f"{fmt(v)} fpm", None),
    "td_g": ("g", lambda v: f"{fmt(v, 2)} g", None),
    "td_pitch": ("pitch", lambda v: f"{signed(v, 1)}°", None),
    "td_point": ("past_m", lambda v: f"{fmt(v)} m", None),
    "centreline": ("right_m", lambda v: f"{fmt(abs(v), 1)} m", None),
    "crab": ("deg", lambda v: f"{fmt(v, 1)}°", None),
    "nose": ("after_s", lambda v: f"{fmt(v, 1)} s", {"nose quick"}),
    "reverse": ("after_s", lambda v: f"{fmt(v, 1)} s", None),
    "reverse_70": ("ias", lambda v: f"{fmt(v)} kt", None),
}
# Checks whose tip isn't the same for every landing, so the review leaves it out
OWN_FIGURES = {"gate_1000", "gate_500", "final", "td_point"}
# Checks listed only when they fail, counted against the landings that touched down
ONLY_WHEN_MISSED = {"bounce": "td_sink"}


def review(landings: list[ReviewedLanding]) -> LandingsReview:
    """landings, newest first. Gives the faults seen in more than one landing
    (in any, for a single landing), the most common share first"""
    n = len(landings)
    least = 2 if n > 1 else 1
    found: dict[tuple[str, str], Fault] = {}
    checked: Counter[str] = Counter()
    values: dict[tuple[str, str], list[float]] = {}
    for landing in landings:
        for check in landing["checks"]:
            if check.grade is None:
                continue
            name = check.check_name
            checked[name] += 1
            measure, _, measured = MEASURES.get(name, (None, None, None))
            for fault in check.faults:
                # The target is the newest landing's, as landings come newest first
                row = found.setdefault(
                    (name, fault),
                    {
                        "key": name,
                        "fault": fault,
                        "text": FAULTS[fault],
                        "check": TITLES[name],
                        "target": debrief_text.target(name, check.measures),
                        "tip": None if name in OWN_FIGURES else TIPS[name][fault],
                        "grade": Grade.OK,
                        "landings": [],
                    },
                )
                row["landings"].append(
                    {
                        "id": landing["id"],
                        "label": landing["label"],
                        "t": check.t,
                        "flown": debrief_text.flown(name, check.measures),
                    }
                )
                value = check.measures.get(measure)
                if value is not None and (measured is None or fault in measured):
                    values.setdefault((name, fault), []).append(value)
                row["grade"] = max(row["grade"], Grade(check.grade))
    faults = []
    for k, row in found.items():
        count = len(row["landings"])
        if count < least:
            continue
        row.update(
            count=count,
            of=checked[ONLY_WHEN_MISSED.get(row["key"], row["key"])],
            typical=MEASURES[row["key"]][1](median(values[k])) if k in values else None,
        )
        faults.append(row)
    faults.sort(key=lambda r: (-r["count"] / max(1, r["of"]), -r["grade"], -r["count"]))
    return {"landings": n, "faults": faults}
