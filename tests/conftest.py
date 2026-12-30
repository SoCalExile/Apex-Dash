"""Keep tests from writing the real Dash log."""
import os
import tempfile
from pathlib import Path

_LOG = Path(tempfile.gettempdir()) / "apex-test-nativedash.log"
os.environ["APEX_NATIVEDASH_LOG"] = str(_LOG)
