from dataclasses import dataclass
import os
import sys

HOME = os.path.expanduser("~")


def _install_record():
    """Where the X-Plane installer writes x-plane_install_12.txt"""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA", os.path.join(HOME, "AppData", "Local"))
    elif sys.platform == "darwin":
        base = os.path.join(HOME, "Library", "Preferences")
    else:
        base = os.path.join(HOME, ".x-plane")
    return os.path.join(base, "x-plane_install_12.txt")


def _steam_dir():
    if sys.platform == "win32":
        steam = os.path.join(
            os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Steam"
        )
    elif sys.platform == "darwin":
        steam = os.path.join(HOME, "Library", "Application Support", "Steam")
    else:
        steam = os.path.join(HOME, ".local", "share", "Steam")
    return os.path.join(steam, "steamapps", "common", "X-Plane 12")


def _recorded_installs():
    try:
        with open(_install_record(), encoding="utf-8", errors="replace") as f:
            return [line.strip() for line in f if line.strip()]
    except OSError:
        return []


def find_xplane_dir():
    """First existing install: installer record, Steam, then common folders"""
    candidates = _recorded_installs() + [
        _steam_dir(),
        os.path.join(HOME, "X-Plane 12"),
        os.path.join(HOME, "Desktop", "X-Plane 12"),
    ]
    if sys.platform == "win32":
        candidates.append(r"C:\X-Plane 12")
    for path in candidates:
        if os.path.isdir(path):
            return os.path.normpath(path)
    return os.path.join(HOME, "X-Plane 12")


DEFAULT_XPLANE_DIR = find_xplane_dir()


@dataclass(frozen=True)
class XPlanePaths:
    """Locations of the data files inside an X-Plane install"""

    root: str = DEFAULT_XPLANE_DIR

    def _join(self, *parts: str):
        return os.path.join(self.root, *parts)

    @property
    def fms_plans(self):
        return self._join("Output", "FMS Plans")

    @property
    def real_weather(self):
        return self._join("Output", "real weather")

    @property
    def cifp(self):
        return self._join("Resources", "default data", "CIFP")

    @property
    def earth_fix(self):
        return self._join("Resources", "default data", "earth_fix.dat")

    @property
    def earth_nav(self):
        return self._join("Resources", "default data", "earth_nav.dat")

    @property
    def earth_awy(self):
        return self._join("Resources", "default data", "earth_awy.dat")

    @property
    def apt(self):
        return self._join(
            "Global Scenery", "Global Airports", "Earth nav data", "apt.dat"
        )
