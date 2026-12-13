"""Argument helpers shared by the tool files (a "_" file: not a tool itself)."""
from __future__ import annotations


def text(args: dict, key: str, what: str) -> str:
    """args[key] as a string, or the error the model reads when it left it out ("… invalid <what> arguments")."""
    try:
        return str(args[key])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError(f"Model returned incomplete or invalid {what} arguments.") from exc
