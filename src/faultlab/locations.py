"""Where faults are placed. The places a fault type can hit are divided about 2:1 between the
dev and the test_seen incidents, so that a test incident never repeats a place of the past cases.
The division is made once per topology and kept in DATA/<topology>/locations.json.
"""
import random

from .faults import REGISTRY
from .plan import seed_from

DRAWS = 300  # enough random picks to see every place of a fault type
TRIES = 60


def key_of(target):
    return f"{target.get('device')}|{target.get('interface')}|{target.get('peer')}"


class _Remembered:
    """The lab, but answering a repeated question from memory: 300 picks ask the same few."""

    def __init__(self, lab):
        self._lab, self._answers = lab, {}

    def __getattr__(self, name):
        return getattr(self._lab, name)

    def sh(self, node, cmd, **options):
        if (node, cmd) not in self._answers:
            self._answers[(node, cmd)] = self._lab.sh(node, cmd, **options)
        return self._answers[(node, cmd)]


def divide(lab, types):
    """{fault type: {place: "dev", "test" or "shared"}}. A type with one place only, such as the
    eBGP session of T2, cannot be divided."""
    lab, out = _Remembered(lab), {}
    for fault in types:
        targets = [REGISTRY[fault].pick(lab, random.Random(s)) for s in range(DRAWS)]
        places = sorted({key_of(t) for t in targets if t})
        out[fault] = {place: "shared" if len(places) < 2 else "test" if i % 3 == 1 else "dev"
                      for i, place in enumerate(places)}
    return out


def _part_of(places, fault, place):
    known = places.get(fault, {})
    if place in known:
        return known[place]
    if len(known) < 2:
        return "shared"
    return "test" if seed_from("loc", fault, place) % 3 == 1 else "dev"


def pick_target(lab, fault, rng, partition, places):
    """(target, the part its place belongs to). Without a partition any place will do. The part
    is "fallback" when no draw hit the wanted one, and the target None when there is no place."""
    target = None
    for _ in range(TRIES if partition else 1):
        target = REGISTRY[fault].pick(lab, rng)
        if target is None or not partition:
            return target, None
        part = _part_of(places, fault, key_of(target))
        if part in (partition, "shared"):
            return target, part
    return target, "fallback"
