"""Detect an active notebook without loading optional Jupyter dependencies."""

import sys


def in_notebook():
    ipython = sys.modules.get("IPython")
    get_shell = getattr(ipython, "get_ipython", None)
    return get_shell is not None and getattr(get_shell(), "kernel", None) is not None
