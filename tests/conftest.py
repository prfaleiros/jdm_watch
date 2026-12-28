import pathlib
import sys

# The Lambda layer's modules (costs, pricing, photos, ...) are imported by name at runtime,
# so tests import them the same way.
SHARED = pathlib.Path(__file__).resolve().parents[1] / "lambdas" / "shared" / "python"
sys.path.insert(0, str(SHARED))

# Streamlit-side helpers that don't call Streamlit (photo_manager, ...).
sys.path.insert(0, str(SHARED.parents[2] / "streamlit_app"))
