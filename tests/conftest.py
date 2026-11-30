import os
import tempfile

# Keep the default module-level app from touching the real database during tests.
os.environ.setdefault("SPM_DB_PATH", os.path.join(tempfile.gettempdir(), "spm_test_default.db"))
