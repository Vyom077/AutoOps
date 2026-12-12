"""Repository-wide pytest setup.

The v1 test-suite builds the app without logging in, so authentication is switched off for it
(``AUTOOPS_AUTH_ENABLED=false``). Auth tests construct their own ``SecuritySettings`` with
``auth_enabled=True``; production defaults to enabled.
"""

import os

os.environ.setdefault("AUTOOPS_AUTH_ENABLED", "false")

# Tests must not pick up a developer's real `.env` (keys would reach real services).
from autoops.config import Settings  # noqa: E402
from autoops.security_config import SecuritySettings  # noqa: E402

Settings.model_config["env_file"] = None
SecuritySettings.model_config["env_file"] = None
