import logging
from contextlib import contextmanager

from nicegui import ui
from nicegui.element import Element


@contextmanager
def disable(button: ui.button):
    button.disable()
    try:
        yield
    finally:
        button.enable()


class LogElementHandler(logging.Handler):
    """A logging handler that emits messages to a log element."""

    def __init__(self, element: ui.log, level: int = logging.NOTSET) -> None:
        self.element = element
        super().__init__(level)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            level_styles = {
                "ERROR": "text-red",
                "WARNING": "text-orange",
                "INFO": "text-gray",
            }
            self.element.push(msg, classes=level_styles.get(record.levelname, "INFO"))
        except Exception:
            self.handleError(record)


class Row(Element):
    def __init__(self) -> None:
        super().__init__(tag="div")
        self.classes("flex flex-1 gap-(--nicegui-default-gap)")


class Col(Element):
    def __init__(self, gap: int = 1) -> None:
        super().__init__(tag="div")
        self.classes(f"flex-col flex flex-1 gap-{gap * 3}")


class Card(ui.card):
    def __init__(self, grow: bool = False, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.style("align-items: normal")
        self.classes("items-baseline gap-1" + (" flex-1" if grow else ""))


class ToggleButton(ui.button):
    def __init__(self, *args, state: bool = False, **kwargs) -> None:
        self._state = state
        super().__init__(*args, **kwargs)
        self.on("click", self.toggle)

    @property
    def value(self):
        return self._state

    def toggle(self) -> None:
        self._state = not self._state
        self.update()

    def update(self) -> None:
        with self.props.suspend_updates():
            self.props(f"color={'secondary' if self._state else 'primary'}")
        super().update()


def bar() -> Row:
    """A row at its natural height, items centred on one line"""
    return Row().classes("flex-nowrap items-center").style("flex: none")
