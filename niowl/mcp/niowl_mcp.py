"""NiOwl MCP server, hooks and local page for coding agents (standard library only).

Entry point only: the code lives in the package niowl_lib/ next to this file, one module per function area
(config, client, store, params, topics, page*, ai_*, onto*, tools, server, hooks, cli). Usage: see niowl_lib/cli.py
or run ``python -I -B niowl_mcp.py help``.
"""
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:                 # `python -I` leaves this folder off sys.path; the package lives here
    sys.path.insert(0, _HERE)

from niowl_lib import cli as _cli          # noqa: E402

MODULES = ('config', 'client', 'fmt', 'store', 'params', 'topics', 'page', 'ai_config', 'ai_engines', 'ai_jobs',
           'onto', 'onto_run', 'onto_search', 'onto_audit', 'onto_populate', 'onto_export', 'onto_align', 'onto_view',
           'onto_jobs', 'page_api', 'page_server', 'tools', 'server', 'hooks', 'cli')


def module(name: str):
    """niowl_lib.<name> (tests patch a function in the module that calls it)."""
    import importlib
    return importlib.import_module('niowl_lib.' + name)


def __getattr__(name):                     # niowl_mcp.X still finds X in whichever module defines it
    import importlib
    for m in MODULES:
        try:
            mod = importlib.import_module('niowl_lib.' + m)
        except ImportError:
            continue
        if name in vars(mod):
            return vars(mod)[name]
    raise AttributeError(name)


class patch_all:
    """Test helper like mock.patch.object(name) but in every niowl_lib module that holds `name` (a name imported
    with `from .x import name` is a separate binding in each importing module). Context manager or start()/stop();
    gives the mock (or new value) of the first module."""

    def __init__(self, name: str, *args, **kw):
        self.name, self.args, self.kw, self.patches = name, args, kw, []

    def start(self):
        import importlib
        from unittest import mock
        first = None
        for m in MODULES:
            try:
                mod = importlib.import_module('niowl_lib.' + m)
            except ImportError:
                continue
            if self.name in vars(mod):
                p = mock.patch.object(mod, self.name, *self.args, **self.kw) if first is None                     else mock.patch.object(mod, self.name, first)
                v = p.start()
                self.patches.append(p)
                first = v if first is None else first
        if not self.patches:
            raise AttributeError(self.name)
        return first

    def stop(self):
        while self.patches:
            self.patches.pop().stop()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
        return False


main = _cli.main

if __name__ == '__main__':
    sys.exit(main())
