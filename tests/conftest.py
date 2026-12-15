"""Every test run uses a throwaway data folder, never the real ~/.ai-tutor."""

import os
import tempfile

os.environ["TUTOR_DATA_DIR"] = tempfile.mkdtemp(prefix="tutor-test-")
