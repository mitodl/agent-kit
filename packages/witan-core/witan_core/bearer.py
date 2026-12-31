"""Checking a bearer token before it goes into a request header.

The HTTP clients refuse an illegal header value with an exception that quotes
it, which puts the token in whatever logs the error.
"""

from __future__ import annotations


def bearer_token(token: str) -> str:
    """``token`` without surrounding whitespace, fit for an ``Authorization`` header.

    :param token: the token as configured. A secret read from a file often ends
        in a newline.
    :returns: the trimmed token.
    :rtype: str
    :raises ValueError: when it is blank, or holds anything but printable ASCII.
        The message says so without quoting the token.
    """
    token = token.strip()
    if not token:
        raise ValueError("is blank")
    if not (token.isascii() and token.isprintable()):
        raise ValueError("contains a character that is not allowed in an HTTP header")
    return token
