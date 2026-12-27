"""Where things live in the repository, so that no other module works out paths."""
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTBED = os.path.join(REPO, "testbed")
KB_SOURCES = os.path.join(REPO, "kb", "sources")
KB_INDEX = os.path.join(REPO, "kb", "index")


def default_testbed():
    """Folders searched for topologies/build/<topology>/inventory.json."""
    env = os.environ.get("IFIP_TESTBED")
    return [env] if env else [TESTBED]
