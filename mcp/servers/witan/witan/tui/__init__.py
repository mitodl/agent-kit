"""A compose-style terminal editor for tasks (``witan task new`` / ``edit``).

Everything Textual-specific lives in :mod:`.app`, which is only imported when
the editor is launched, so the rest of the CLI never needs the ``tui`` extra.
The editor talks to the graph only through :class:`.service.TaskService`.
"""
