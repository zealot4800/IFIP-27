"""XLRCA: cross-layer root-cause analysis with a language model.

  python -m rca diagnose   diagnose one recorded incident
  python -m rca evaluate   score XLRCA on labelled incidents
  python -m rca kb         build or list the knowledge base
  python -m rca compile    turn telemetry into evidence records, without asking the model

Add --help to any of them for its options.
"""
import importlib
import sys

COMMANDS = {
    "diagnose": "rca.diagnose",
    "evaluate": "rca.evaluation.evaluate",
    "kb": "rca.knowledge.kb",
    "compile": "rca.evidence.cli",
}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] in COMMANDS:
        return importlib.import_module(COMMANDS[argv[0]]).main(argv[1:])
    asked = bool(argv) and argv[0] in ("-h", "--help", "help")
    print(__doc__.strip(), file=sys.stdout if asked else sys.stderr)
    return 0 if asked else 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
