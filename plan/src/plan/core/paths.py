import os
from pathlib import Path

# Settings and flight log, fixed so they don't depend on the launch directory
DATA_DIR = Path(os.environ.get("NICEGUI_STORAGE_PATH", "~/.plan-ui")).expanduser()
# Downloads and rendered charts, safe to delete
CACHE_DIR = DATA_DIR / "cache"
