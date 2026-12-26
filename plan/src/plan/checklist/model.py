import operator
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import Callable
from typing import Literal
from typing import TypedDict

import yaml


class Condition(TypedDict, total=False):
    """A sense or when condition: dref with one of COMPARISONS, plan alone, or
    all or any of several conditions"""

    dref: str
    # Name of the plan value the item depends on
    plan: str
    all: "list[Condition]"
    any: "list[Condition]"
    eq: float
    ne: float
    lt: float
    le: float
    gt: float
    ge: float


class AuditItem(TypedDict):
    """An item left undone at the end of a flight"""

    # Checklist name
    list: str
    item: str
    # missed when the sim could have ticked it
    status: Literal["missed", "unconfirmed"]


CHECKLISTS_PATH = Path(__file__).with_name("checklists.yaml")

ITEM_KEYS = {"item", "result", "sense", "plan", "note", "when"}
CHECKLIST_KEYS = {"name", "phase", "items", "when"}
COMPARISONS = {
    "eq": operator.eq,
    "ne": operator.ne,
    "lt": operator.lt,
    "le": operator.le,
    "gt": operator.gt,
    "ge": operator.ge,
}
# Decimal places datarefs in conditions are subscribed with
CONDITION_PRECISION = 2


def dref_key(dref: str) -> str:
    """Subscription key of a condition's dataref"""
    return f"{dref},{CONDITION_PRECISION}"


def condition_drefs(condition: Condition) -> set[str]:
    """The datarefs a sense or when condition reads"""
    if "all" in condition or "any" in condition:
        parts = condition.get("all") or condition.get("any")
        return set().union(*(condition_drefs(part) for part in parts))
    if "plan" in condition:
        return set()
    return {condition["dref"]}


def condition_met(
    condition: Condition, value: Callable[[str], float | None]
) -> bool | None:
    """Whether the condition holds with value(dataref), None while a
    dataref it needs has no value yet"""
    if "all" in condition or "any" in condition:
        results = [
            condition_met(part, value)
            for part in condition.get("all") or condition["any"]
        ]
        if None in results:
            return None
        return all(results) if "all" in condition else any(results)
    current = value(condition["dref"])
    if current is None:
        return None
    ((name, expected),) = ((k, v) for k, v in condition.items() if k in COMPARISONS)
    return COMPARISONS[name](current, expected)


@dataclass(frozen=True)
class Item:
    item: str
    result: str
    # Dataref condition that ticks the item
    sense: Condition | None = None
    # Name of the plan value the result is checked against
    plan: str | None = None
    note: str | None = None
    # Condition for the item to be needed; skipped when it doesn't hold
    when: Condition | None = None


@dataclass(frozen=True)
class Checklist:
    name: str
    phase: str
    items: tuple[Item, ...]
    # Condition for the checklist to be needed; skipped when it doesn't hold
    when: Condition | None = None


def load(path: Path = CHECKLISTS_PATH) -> list[Checklist]:
    """Checklists from the YAML file, in flight order"""
    with open(path) as f:
        raw = yaml.safe_load(f)
    checklists = []
    for entry in raw:
        unknown = set(entry) - CHECKLIST_KEYS
        if unknown:
            raise ValueError(f"{entry.get('name')}: unknown {sorted(unknown)}")
        items = []
        for item in entry["items"]:
            unknown = set(item) - ITEM_KEYS
            if unknown:
                raise ValueError(
                    f"{entry['name']}: {item.get('item')}: unknown {sorted(unknown)}"
                )
            items.append(
                Item(
                    item=item["item"],
                    result=str(item.get("result", "")),
                    sense=item.get("sense"),
                    plan=item.get("plan"),
                    note=item.get("note"),
                    when=item.get("when"),
                )
            )
        checklists.append(
            Checklist(entry["name"], entry["phase"], tuple(items), entry.get("when"))
        )
    return checklists


def subscriptions(checklists: list[Checklist]) -> list[str]:
    """Subscription keys for every dataref the conditions read"""
    drefs = set()
    for checklist in checklists:
        if checklist.when:
            drefs |= condition_drefs(checklist.when)
        for item in checklist.items:
            for condition in (item.sense, item.when):
                if condition:
                    drefs |= condition_drefs(condition)
    return sorted(dref_key(d) for d in drefs)


@dataclass
class ChecklistState:
    """Which items are ticked, by the sim or by hand, kept across popup opens
    until reset"""

    checklists: list[Checklist]
    # Items the sim has ticked by their sense condition; a tick stays once made
    sensed: set[tuple[int, int]] = field(default_factory=set)
    # Items ticked or unticked by hand, which wins over the sim
    overrides: dict[tuple[int, int], bool] = field(default_factory=dict)
    # Items not needed this flight, by their when condition
    skipped: set[tuple[int, int]] = field(default_factory=set)
    # Items not needed by the plan as it stands, like the LS button on a
    # visual approach; redone each update as the plan can change
    plan_skipped: set[tuple[int, int]] = field(default_factory=set)
    # Values seen first by "changed" sense conditions, by item
    baselines: dict[tuple[int, int], float] = field(default_factory=dict)
    # Checklist shown when the popup opens
    selected: int = 0
    # Flight phase, the checklists' phase: values
    phase: str = "preflight"
    # Phases the sim was followed through, not jumped over, like those
    # before the one the app is started in
    followed: set[str] = field(default_factory=set)

    def is_ticked(self, checklist: int, item: int) -> bool:
        key = (checklist, item)
        return self.overrides.get(key, key in self.sensed)

    def is_sensed(self, checklist: int, item: int) -> bool:
        """Ticked by the sim rather than by hand"""
        key = (checklist, item)
        return key in self.sensed and key not in self.overrides

    def is_skipped(self, checklist: int, item: int) -> bool:
        key = (checklist, item)
        return key in self.skipped or key in self.plan_skipped

    def toggle(self, checklist: int, item: int):
        self.overrides[(checklist, item)] = not self.is_ticked(checklist, item)

    def _items(self, checklist: int):
        return range(len(self.checklists[checklist].items))

    def of_phase(self, phase: str) -> list[int]:
        """The checklists for a flight phase"""
        return [
            c for c, checklist in enumerate(self.checklists) if checklist.phase == phase
        ]

    def started(self, checklist: int) -> bool:
        return any(self.is_ticked(checklist, i) for i in self._items(checklist))

    def done(self, checklist: int) -> int:
        return sum(
            1
            for i in self._items(checklist)
            if self.is_ticked(checklist, i) or self.is_skipped(checklist, i)
        )

    def complete(self, checklist: int) -> bool:
        return self.done(checklist) == len(self.checklists[checklist].items)

    def audit(self) -> list[AuditItem]:
        """Items neither ticked nor skipped on the lists of phases followed,
        for a flight that's over: "missed" when the sim could have ticked
        them, "unconfirmed" when only a click can"""
        found = []
        for c, checklist in enumerate(self.checklists):
            if checklist.phase not in self.followed:
                continue
            for i, item in enumerate(checklist.items):
                if self.is_ticked(c, i) or self.is_skipped(c, i):
                    continue
                status = "missed" if item.sense or item.plan else "unconfirmed"
                found.append(
                    {"list": checklist.name, "item": item.item, "status": status}
                )
        return found

    def update_sensed(
        self,
        checklist: int,
        value: Callable[[str], float | None],
        plan_ok: Callable[[Item], bool | None] = lambda item: None,
    ) -> bool:
        """Ticks the checklist's items the sim shows done: their sense
        condition holds and their plan check, if any, isn't failing; or, with
        no sense condition, their plan check passes. Only the checklist in use
        is sensed, as a later list's state, like seat belts off, is often
        already true early in the flight. True when anything newly ticked"""
        before = len(self.sensed)
        for i, item in enumerate(self.checklists[checklist].items):
            if item.sense and item.sense.get("changed"):
                done = self._changed((checklist, i), value(item.sense["dref"]))
            elif item.sense:
                done = condition_met(item.sense, value) and (
                    not item.plan or plan_ok(item) is not False
                )
            else:
                done = bool(item.plan) and plan_ok(item) is True
            if done:
                self.sensed.add((checklist, i))
        return len(self.sensed) != before

    def _changed(self, key: tuple[int, int], current: float | None) -> bool:
        """Whether the value differs from the first one seen for the item"""
        if current is None:
            return False
        baseline = self.baselines.setdefault(key, current)
        return current != baseline

    def update_skips(
        self,
        value: Callable[[str], float | None],
        plan_needs: Callable[[str], bool | None] = lambda name: None,
    ) -> bool:
        """Skips items and checklists whose when condition doesn't hold,
        unless something in them is already ticked. A dataref skip stays until
        reset, so a list isn't skipped while it's being worked through; a
        "plan" condition, named for plan_needs, follows the plan. True when
        the skips changed"""
        before = (set(self.skipped), set(self.plan_skipped))
        self.plan_skipped.clear()
        for c, checklist in enumerate(self.checklists):
            if (
                checklist.when
                and not self.started(c)
                and condition_met(checklist.when, value) is False
            ):
                self.skipped |= {(c, i) for i in self._items(c)}
            for i, item in enumerate(checklist.items):
                if not item.when or self.is_ticked(c, i):
                    continue
                if "plan" in item.when:
                    if plan_needs(item.when["plan"]) is False:
                        self.plan_skipped.add((c, i))
                elif condition_met(item.when, value) is False:
                    self.skipped.add((c, i))
        return (self.skipped, self.plan_skipped) != before

    def reset(self, checklist: int | None = None):
        """Unticks one checklist, or all of them"""
        if checklist is None:
            self.sensed.clear()
            self.overrides.clear()
            self.skipped.clear()
            self.plan_skipped.clear()
            self.baselines.clear()
            self.selected = 0
            self.phase = "preflight"
            self.followed.clear()
        else:
            self.sensed = {t for t in self.sensed if t[0] != checklist}
            self.overrides = {
                t: v for t, v in self.overrides.items() if t[0] != checklist
            }
            self.skipped = {t for t in self.skipped if t[0] != checklist}
            self.baselines = {
                t: v for t, v in self.baselines.items() if t[0] != checklist
            }
