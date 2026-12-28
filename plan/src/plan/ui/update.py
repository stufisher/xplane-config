"""Toolbar button that pulls a newer main from GitHub"""

import asyncio
import logging
import os
import subprocess
from contextlib import contextmanager
from pathlib import Path

from nicegui import run
from nicegui import ui

from .widgets import disable

REPOSITORY_URL = "https://github.com/stufisher/xplane-config"
GIT_OPTIONS = {
    "cwd": Path(__file__).parent,
    "capture_output": True,
    "text": True,
    "check": True,
    "timeout": 60,
    # Fail rather than wait for a password in the terminal
    "env": {**os.environ, "GIT_TERMINAL_PROMPT": "0"},
}
GIT_ERRORS = (OSError, subprocess.SubprocessError)

logger = logging.getLogger(__name__)


def current_branch() -> str:
    """Empty when a commit is checked out rather than a branch"""
    return subprocess.run(
        ["git", "branch", "--show-current"],  # noqa: S607
        **GIT_OPTIONS,
    ).stdout.strip()


def current_commit() -> str:
    """The commit checked out and its date: 1ee44cc · 2026-12-28"""
    return subprocess.run(
        ["git", "log", "-1", "--format=%h · %cs"],  # noqa: S607
        **GIT_OPTIONS,
    ).stdout.strip()


def new_commits() -> list[str]:
    """Titles of the remote main's commits that the current branch doesn't
    have, newest first; none when main itself has commits of its own, as it
    can't be fast-forwarded"""
    branch = current_branch()
    if not branch:
        return []
    subprocess.run(
        ["git", "fetch", "--quiet", "origin", "main"],  # noqa: S607
        # The app waits for this to start
        **{**GIT_OPTIONS, "timeout": 10},
    )
    own = subprocess.run(
        ["git", "rev-list", "--count", "origin/main..HEAD"],  # noqa: S607
        **GIT_OPTIONS,
    ).stdout.strip()
    if branch == "main" and own != "0":
        return []
    return subprocess.run(
        ["git", "log", "--no-merges", "--format=%s", "HEAD..origin/main"],  # noqa: S607
        **GIT_OPTIONS,
    ).stdout.splitlines()


def pull():
    subprocess.run(
        ["git", "pull", "--ff-only", "--quiet", "origin", "main"],  # noqa: S607
        **GIT_OPTIONS,
    )


def reason(error: Exception) -> str:
    """Git's own message when it has one"""
    if isinstance(error, subprocess.CalledProcessError) and error.stderr:
        return error.stderr.strip()
    return str(error)


async def show_about():
    """What the app is and which version is checked out"""
    try:
        commit = await run.io_bound(current_commit)
    except GIT_ERRORS as e:
        logger.info("Could not read the version: %s", reason(e))
        commit = "unknown"
    with _dialog("X-Plane EFB") as dialog:
        ui.label("Flight planning companion and EFB for X-Plane 12")
        ui.label(f"Version {commit}").classes("text-grey-6")
        ui.link("GitHub", REPOSITORY_URL, new_tab=True).classes("text-secondary")
        with ui.row().classes("w-full justify-end"):
            ui.button("Close", on_click=dialog.close).props("flat no-caps")


class Updater:
    """The update's state, shared by every open page's button"""

    def __init__(self):
        self._commits: list[str] = []
        self._pulled = False
        # One pull at a time, whichever page asks
        self._lock = asyncio.Lock()

    def check(self):
        """Look for an update, before the server starts"""
        try:
            self._commits = new_commits()
        except GIT_ERRORS as e:
            logger.info("Could not check for an update: %s", reason(e))

    def build(self) -> ui.button:
        button = ui.button(icon="system_update_alt", on_click=self._open)
        button.props("color=secondary").tooltip("Update available")
        button.set_visibility(bool(self._commits))
        return button

    async def _open(self):
        if self._pulled:
            self._show_restart()
            return
        try:
            branch = await run.io_bound(current_branch)
        except GIT_ERRORS as e:
            ui.notify(f"Update failed: {reason(e)}", type="negative")
            return
        self._show_details(branch)

    def _show_details(self, branch: str):
        """What the update brings, with a button to pull it when on main"""
        count = len(self._commits)
        with _dialog("Update available") as dialog:
            ui.label(f"{count} new commit{'s' if count != 1 else ''} on main:")
            with ui.column().classes("w-full gap-1 overflow-auto max-h-64 text-sm"):
                for title in self._commits:
                    ui.label(f"• {title}")
            if branch != "main":
                # Merging into work in progress is left to the user
                ui.label(
                    f"On {branch or 'no branch'}: switch to main to update"
                ).classes("text-orange")
            with ui.row().classes("w-full justify-end"):
                ui.button("Close", on_click=dialog.close).props("flat")
                if branch == "main":
                    ui.button("Update", on_click=lambda: self._confirm(dialog))

    def _confirm(self, details: ui.dialog):
        async def update():
            with disable(button):
                pulled = await self._pull()
            if pulled:
                self._show_restart()
                details.close()
            sure.close()

        with _dialog("Update now?") as sure:
            ui.label("This pulls the latest main from GitHub.")
            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=sure.close).props("flat")
                button = ui.button("Update", on_click=update)

    async def _pull(self) -> bool:
        async with self._lock:
            if not self._pulled:
                try:
                    await run.io_bound(pull)
                except GIT_ERRORS as e:
                    logger.warning("Update failed: %s", reason(e))
                    ui.notify(
                        f"Update failed: {reason(e)}", type="negative", multi_line=True
                    )
                    return False
                self._pulled = True
        return True

    def _show_restart(self):
        with _dialog("Update downloaded") as dialog:
            ui.label("Restart the app to use it.")
            with ui.row().classes("w-full justify-end"):
                ui.button("Close", on_click=dialog.close).props("flat")


@contextmanager
def _dialog(title: str):
    """An open dialog, made on the page so it outlives the one it's opened from"""
    with ui.context.client.layout, ui.dialog() as dialog, ui.card():
        ui.label(title).classes("text-subtitle1")
        yield dialog
    dialog.on("hide", dialog.delete)
    dialog.open()
