"""Shared test setup. Runs before any test module imports oculus."""

import os

# Keep the developer's real .env (model tiers, API keys) out of tests: oculus.config skips
# load_dotenv when this is set, so tests see only the settings they set themselves.
os.environ["OCULUS_SKIP_DOTENV"] = "1"
# Browser/API integration tests use loopback fixture servers; unit tests for the
# default-deny policy construct TargetPolicy with allow_private_targets=False.
os.environ["OCULUS_ALLOW_PRIVATE_TARGETS"] = "1"
