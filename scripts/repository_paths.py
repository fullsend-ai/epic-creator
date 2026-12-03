"""Repository-resolution path constants (ADR-0176).

The single definition of where epic-creator keeps the loaded resolver
sources and its resolution artifacts. scripts/pipeline_state.py and
scripts/repository_resolution.py both import from here, so moving either
location is one edit, not three. Kept in its own module so importing the
constants does not pull in the resolver stack.
"""

SOURCES_DIR = "tmp/repo-resolution/sources"
MANIFEST_PATH = f"{SOURCES_DIR}/manifest.json"
RESOLUTION_DIR = "artifacts/repo-resolution"
