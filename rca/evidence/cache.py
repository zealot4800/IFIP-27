"""Compiled evidence on disk, one JSON per incident, reused while the compiler
version and the reference window are the same."""
import json
import os

from .. import __version__
from .compiler import compile_incident


def compiled_for(inc, cache):
    if cache:
        p = os.path.join(cache, f"{inc.id}.evidence.json")
        if os.path.exists(p):
            with open(p) as f:
                c = json.load(f)
            if c.get("version") == __version__ and c.get("ref_end") == inc.ref_end:
                return c
    c = compile_incident(inc)
    c["version"], c["ref_end"] = __version__, inc.ref_end
    if cache:
        os.makedirs(cache, exist_ok=True)
        with open(os.path.join(cache, f"{inc.id}.evidence.json"), "w") as f:
            json.dump(c, f, separators=(",", ":"))
    return c
