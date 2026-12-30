"""Paths as the index keeps them and as they are printed: with / on every system."""
import os


def relpath(p, start=None):
    try:
        r = os.path.relpath(p, start) if start is not None else os.path.relpath(p)
    except ValueError:  # another drive on Windows
        r = os.path.abspath(p)
    return r.replace(os.sep, "/") if os.sep != "/" else r
