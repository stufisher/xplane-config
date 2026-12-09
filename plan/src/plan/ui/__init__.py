import os

from ..core.paths import DATA_DIR

# NiceGUI reads its storage path when first imported
os.environ["NICEGUI_STORAGE_PATH"] = str(DATA_DIR)


def main():
    # Imported here so `python -m plan.ui.app` loads app.py only once
    from .app import main

    main()
