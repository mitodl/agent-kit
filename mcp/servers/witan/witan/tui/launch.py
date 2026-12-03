"""Run the editor and report its outcome; the one place the CLI touches Textual."""

from __future__ import annotations

from .service import SaveResult, TaskService

INSTALL_HINT = "The task editor needs the `tui` extra: pip install 'witan-council[tui]'"


def run_editor(
    slug: str | None = None, service: TaskService | None = None
) -> SaveResult | None:
    """Open the compose screen for a new task (``slug=None``) or ``slug``.

    Returns the save outcome, or ``None`` when the user cancelled. Raises
    ``ImportError`` (with :data:`INSTALL_HINT`) when Textual is not installed.
    """
    try:
        from .app import TaskEditor
    except ImportError as exc:
        raise ImportError(INSTALL_HINT) from exc
    return TaskEditor(service or TaskService(), slug).run()
