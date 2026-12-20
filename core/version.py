"""The version of this build. The release workflow builds the image with
--build-arg VERSION=<tag without the v>, which the Dockerfile sets as
DIFFPLANE_VERSION; anything else (a local build, a checkout) reports "dev"."""

import os

VERSION = os.environ.get("DIFFPLANE_VERSION", "").strip() or "dev"
