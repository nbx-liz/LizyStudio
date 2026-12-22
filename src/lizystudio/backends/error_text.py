"""Text from an exception or a log record, made fit to show (P-0117, P-0118).

It can come from any library, so it can hold a local path, control characters
or any length. :func:`without_paths` replaces the paths; :func:`safe_text`
and :func:`safe_reason` also hide web addresses and make it one bounded,
printable line.
"""

from __future__ import annotations

import re

#: Characters :func:`safe_text` keeps (a longer text ends in an ellipsis).
MAX_REASON_CHARS = 300

#: What an absolute path inside a warning's text becomes.
PATH_PLACEHOLDER = "<path>"

# Applied in this order; each replaces a whole match with the placeholder.
# A quoted span that starts like an absolute path, up to its closing quote
# (so a path with spaces goes whole); the quotes are kept.
_QUOTED_PATH = re.compile(
    r"""(?P<q>['"])(?:file://|[A-Za-z]:[\\/]|\\\\|/)[^'"\r\n]*(?P=q)""",
    re.IGNORECASE,
)
# A ``file:`` URI.
_FILE_URI = re.compile(r"""file://[^\s'"<>]*""", re.IGNORECASE)
# A Windows drive path (``C:\`` or ``C:/``) and a UNC path (``\\host\share``).
_WINDOWS_PATH = re.compile(r"""(?<![\w])[A-Za-z]:[\\/][^\s'"<>]*""")
_UNC_PATH = re.compile(r"""(?<![\w\\])\\\\[^\s\\'"<>]+\\[^\s'"<>]*""")
# A POSIX absolute path: one or more ``/`` not preceded by a word character or
# ``/`` (so ``and/or`` and ``1/2`` are kept), then at least one path character
# that is not ``/``. A colon before it is allowed (``read:/srv/x``,
# ``sqlite:////srv/x``). ``word://a/b`` can be a URL or an absolute path after a
# word, so only a web address is kept; any other scheme loses what follows it.
# It ends at whitespace or a quote.
_WEB_HOST = r"(?<!\bhttp:)(?<!\bhttps:)(?<!\bftp:)"
_POSIX_PATH = re.compile(
    rf"""(?<![\w/])(?:/|{_WEB_HOST}//|/{{3,}})[^\s/'"<>]+(?:/[^\s/'"<>]*)*""",
    re.IGNORECASE,
)
# Two or more ``/`` and what follows, whatever is before them; the first also
# takes the spaces up to a closing quote.
_QUOTED_SLASHES = re.compile(
    r"""(?P<q>['"])(?P<head>[^'"\r\n]*?)/{2,}[^\s/'"][^'"\r\n]*(?P=q)"""
)
_SLASHES = re.compile(r"""/{2,}[^\s/'"<>][^\s'"<>]*""")


def without_paths(text: str) -> str:
    """*text* with every absolute path replaced by :data:`PATH_PLACEHOLDER`.

    Covers POSIX absolute paths, Windows drive and UNC paths, and ``file:``
    URIs. Deterministic: the same input always gives the same output. A
    path ends at whitespace or a quote unless it is quoted, so an unquoted
    path with a space keeps its tail after the space (relative, no root).
    """
    return _without_unquoted_paths(_without_quoted_paths(text))


def _without_quoted_paths(text: str) -> str:
    return _QUOTED_PATH.sub(
        lambda m: f"{m.group('q')}{PATH_PLACEHOLDER}{m.group('q')}", text
    )


def _without_unquoted_paths(text: str) -> str:
    for pattern in (_FILE_URI, _WINDOWS_PATH, _UNC_PATH, _POSIX_PATH):
        text = pattern.sub(PATH_PLACEHOLDER, text)
    return text


def _without_paths_or_urls(text: str) -> str:
    """:func:`without_paths`, and whatever follows two slashes. A word before
    ``://`` can be a URL's scheme or the end of a sentence about a path; this
    does not try to tell, so a web address goes too."""
    text = _QUOTED_SLASHES.sub(
        lambda m: f"{m.group('q')}{m.group('head')}{PATH_PLACEHOLDER}{m.group('q')}",
        _without_quoted_paths(text),
    )
    return _SLASHES.sub(PATH_PLACEHOLDER, _without_unquoted_paths(text))


def safe_text(text: str, *, hide: str = "") -> str:
    """*text* as one printable line of at most :data:`MAX_REASON_CHARS`.

    *hide* is a path the caller knows of; it goes whole even where
    :func:`without_paths` could not see its end (an unquoted space).
    """
    if hide:
        text = text.replace(hide, PATH_PLACEHOLDER)
    text = "".join(c if c.isprintable() else " " for c in text)
    text = " ".join(_without_paths_or_urls(text).split())
    if len(text) <= MAX_REASON_CHARS:
        return text
    return text[: MAX_REASON_CHARS - 1] + "\N{HORIZONTAL ELLIPSIS}"


def safe_reason(exc: BaseException) -> str:
    """``<type>: <message>`` of *exc* through :func:`safe_text`; the type alone
    when the exception has no message or cannot print it."""
    name = type(exc).__name__
    try:
        message = str(exc)
    except Exception:  # noqa: BLE001 - a hostile ``__str__`` must not replace *exc*
        message = ""
    filename = getattr(exc, "filename", None)
    hide = filename if isinstance(filename, str) else ""
    return safe_text(f"{name}: {message}" if message.strip() else name, hide=hide)


__all__ = [
    "MAX_REASON_CHARS",
    "PATH_PLACEHOLDER",
    "safe_reason",
    "safe_text",
    "without_paths",
]
