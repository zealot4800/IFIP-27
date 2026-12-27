"""Command line of the architecture.

  python -m rca compile    incidents to evidence records and a dependency graph (JSON)
  python -m rca kb         build or list the knowledge-base index
  python -m rca evaluate   score the baselines, the pipeline and its ablations
  python -m rca explain    why the grounding checker accepted or rejected an answer

Add --help to any of them for its options.
"""
import importlib
import sys

COMMANDS = {
    "compile": "rca.evidence.cli",
    "kb": "rca.knowledge.kb",
    "evaluate": "rca.evaluation.evaluate",
    "explain": "rca.reasoning.explain",
}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] in COMMANDS:
        return importlib.import_module(COMMANDS[argv[0]]).main(argv[1:])
    asked = bool(argv) and argv[0] in ("-h", "--help", "help")
    print(__doc__.strip(), file=sys.stdout if asked else sys.stderr)
    return 0 if asked else 2


if __name__ == "__main__":
    sys.exit(main())
