"""Settings for pytest: the 'test' profile, with uploads stored in a throwaway directory."""

import os
import tempfile

os.environ["BIM_ENV"] = "test"
os.environ.setdefault("STORAGE_ROOT", tempfile.mkdtemp(prefix="bim-test-storage-"))

from .settings import *  # noqa: E402, F403
