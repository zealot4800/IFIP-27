"""Where things live in the repository, so that no other module works out paths."""
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOPOLOGIES = os.path.join(REPO, "src", "topologies", "build")
KB_SOURCES = os.path.join(REPO, "kb", "sources")
KB_INDEX = os.path.join(REPO, "kb", "index")
