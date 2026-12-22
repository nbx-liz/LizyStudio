"""The text of an exception, made fit for one line of a message (P-0118)."""

from __future__ import annotations

#: Characters :func:`one_line` keeps (a longer text ends in an ellipsis).
MAX_REASON_CHARS = 300


def one_line(text: str) -> str:
    """*text* as one printable line of at most :data:`MAX_REASON_CHARS`.

    Its words are kept as they are, a path among them included, as in any
    other job error.
    """
    text = "".join(c if c.isprintable() else " " for c in text)
    text = " ".join(text.split())
    if len(text) <= MAX_REASON_CHARS:
        return text
    return text[: MAX_REASON_CHARS - 1] + "\N{HORIZONTAL ELLIPSIS}"


def reason_of(exc: BaseException) -> str:
    """``<type>: <message>`` of *exc* through :func:`one_line`; the type alone
    when the exception has no message or cannot print it."""
    name = type(exc).__name__
    try:
        message = str(exc)
    except Exception:  # noqa: BLE001 - a hostile ``__str__`` must not replace *exc*
        message = ""
    return one_line(f"{name}: {message}" if message.strip() else name)


__all__ = ["MAX_REASON_CHARS", "one_line", "reason_of"]
