"""AutoOps: a self-hosted AI on-call engineer for Docker Compose projects."""

import os

# The release images set AUTOOPS_BUILD_VERSION (the git tag); a source checkout reports the
# project version.
__version__ = os.environ.get("AUTOOPS_BUILD_VERSION") or "2.0.0"
