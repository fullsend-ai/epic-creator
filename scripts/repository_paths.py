"""Repository-resolution path constants (ADR-0176).

The single definition of where epic-creator keeps the loaded resolver
sources and its resolution artifacts for Python code: pipeline_state.py,
repository_resolution.py, check_decompose_progress.py, and
artifact_utils.py all import from here, so moving either location is one
edit. Shell scripts keep their own literals (they cannot import Python);
their paths are covered by tests that run them. Kept in its own module
so importing the constants does not pull in the resolver stack.
"""

SOURCES_DIR = "tmp/repo-resolution/sources"
MANIFEST_PATH = f"{SOURCES_DIR}/manifest.json"
RESOLUTION_DIR = "artifacts/repo-resolution"


def request_path(strat_id):
    return f"{RESOLUTION_DIR}/{strat_id}-request.json"


def result_path(strat_id):
    return f"{RESOLUTION_DIR}/{strat_id}-result.json"


def verified_path(strat_id):
    return f"{RESOLUTION_DIR}/{strat_id}-verified.json"


def marker_path(strat_id):
    return f"{RESOLUTION_DIR}/{strat_id}-resolve-complete"
