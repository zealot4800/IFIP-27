"""Score XLRCA on recorded incidents.

  python -m rca evaluate --data data/full              every test incident
  python -m rca evaluate --data data/full --limit 20   a quick look: 20 of them, always the same

The dev incidents are left out: they are the past cases of the knowledge base. Every answer is
stored as soon as it is there, so an evaluation that was stopped goes on where it was. Writes
to --out:
  results.json      all scores, per split
  predictions.csv   one line per answer
  answers/          the prompt, the answer and the checker's verdict for each incident
"""
import argparse
import json
import os
import random
import sys
import time

from ..incident import load_incidents
from ..pipeline import Pipeline, add_options
from . import report
from .metrics import score

TEST_SPLITS = ["test_seen", "test_heldout", "normal", "stress_transient", "stress_composite"]


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="rca evaluate", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", nargs="+", required=True, metavar="DIR", help="dataset folders")
    ap.add_argument("--split", nargs="+", default=TEST_SPLITS, help="splits to score, or all (default: all but dev)")
    ap.add_argument("--limit", type=int, metavar="N", help="score a fixed random sample of N incidents only")
    ap.add_argument("--runs", type=int, default=1, help="ask about every incident this many times (default 1; the "
                    "model runs at temperature 0, so repeated answers hardly differ)")
    ap.add_argument("--out", help="results folder (default results/<model>)")
    add_options(ap)
    return ap.parse_args(argv)


def load(a):
    incidents, skipped = load_incidents(a.data, None if a.split == ["all"] else a.split)
    if a.limit and a.limit < len(incidents):
        incidents = sorted(random.Random(0).sample(incidents, a.limit), key=lambda i: i.path)
    if not incidents:
        raise SystemExit(f"no incidents to score under {', '.join(a.data)}"
                         + (f"; left out: {dict(skipped)}" if skipped else ""))
    print(f"{len(incidents)} incidents" + (f"; left out: {dict(skipped)}" if skipped else ""))
    return incidents, dict(skipped)


class Answers:
    """The answers of one run on disk. One given under other settings does not count."""

    def __init__(self, folder, run, fingerprint):
        self.folder, self.run, self.fingerprint = folder, run, fingerprint
        os.makedirs(folder, exist_ok=True)

    def _path(self, inc):
        return os.path.join(self.folder, f"{inc.id}.r{self.run}.json")

    def get(self, inc):
        try:
            with open(self._path(inc)) as f:
                stored = json.load(f)
        except (FileNotFoundError, ValueError):
            return None
        return (stored["prediction"], stored["record"]) if stored["fingerprint"] == self.fingerprint else None

    def put(self, inc, prediction, record):
        path = self._path(inc)
        with open(path + ".tmp", "w") as f:
            json.dump({"fingerprint": self.fingerprint, "prediction": prediction, "record": record}, f)
        os.replace(path + ".tmp", path)


def run_all(incidents, pipeline, answers, seed):
    """[(incident, prediction, record)], asking only for the answers that are not stored yet."""
    known = {inc.id: answers.get(inc) for inc in incidents}
    todo = [inc for inc in incidents if known[inc.id] is None]
    if len(todo) < len(incidents):
        print(f"{len(incidents) - len(todo)} answers were stored already, {len(todo)} to go")
    started = time.time()
    for k, inc in enumerate(todo, 1):
        try:
            prediction, record = pipeline.run(inc, seed)
        except OSError as e:  # the server is gone: stop here rather than count every incident as missed
            raise SystemExit(f"cannot reach the model server: {e}\nIs Ollama running, and are the models there? "
                             "Start again to go on from here.") from e
        inc.unload()
        answers.put(inc, prediction, record)
        known[inc.id] = answers.get(inc)
        left = (time.time() - started) / k * (len(todo) - k)
        print(f"[{k}/{len(todo)}] {inc.id:26} {'+'.join(inc.truth['types'])} -> {prediction['type']}"
              + ("" if prediction["type"] in inc.truth["types"] else "  WRONG")
              + f"   ({_duration(left)} left)", flush=True)
    return [(inc, *known[inc.id]) for inc in incidents]


def _duration(seconds):
    return f"{seconds / 3600:.1f} h" if seconds >= 3600 else f"{seconds / 60:.0f} min" if seconds >= 60 else f"{seconds:.0f} s"


def score_splits(results, causes_of):
    splits = {name: [r for r in results if r[0].split == name] for name in dict.fromkeys(r[0].split for r in results)}
    return {**{name: score(part, causes_of) for name, part in sorted(splits.items())}, "all": score(results, causes_of)}


def main(argv=None):
    a = parse_args(argv)
    incidents, skipped = load(a)
    pipeline = Pipeline(a)
    if "case" not in pipeline.kb.partitions():
        print("note: the knowledge base has no past cases; build it with: python -m rca kb build --cases-from DATA")
    out = a.out or os.path.join("results", pipeline.llm.model.replace(":", "-").replace("/", "-"))
    runs = [run_all(incidents, pipeline, Answers(os.path.join(out, "answers"), k, pipeline.fingerprint), seed=k)
            for k in range(a.runs)]

    causes_of = {c["id"]: c["causes"] for c in pipeline.kb.chunks}
    scores = [score_splits(results, causes_of) for results in runs]
    with open(os.path.join(out, "results.json"), "w") as f:
        json.dump({"settings": {**pipeline.settings, "data": a.data, "incidents": len(incidents), "left_out": skipped},
                   "scores": scores[0], "repeated_runs": scores[1:]}, f, indent=1)
    report.write_csv(os.path.join(out, "predictions.csv"), runs)

    print(f"\nXLRCA with {pipeline.llm.model} on {len(incidents)} incidents\n\n{report.table(scores[0])}\n"
          + report.details(scores[0]["all"]) + (f"\n\n{report.spread(scores)}" if a.runs > 1 else "")
          + f"\n\nWrote {out}/results.json and {out}/predictions.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
