"""Loads the offline guard before a test script's first line.

`tests/run_all.py` puts this folder on PYTHONPATH for every script it starts;
Python imports a module named `sitecustomize` at start-up when one is on the
path. The guard itself, and why it exists, is tests/_offline.py.
"""
import os
import sys

if os.environ.get("WIKIMATICA_OFFLINE_TESTS") == "1":
    _tests = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, _tests)
    try:
        import _offline  # noqa: F401 - importing it switches it on
    finally:
        sys.path.remove(_tests)
