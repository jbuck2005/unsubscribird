"""The bird portal: a small, private, viewing-only site for visits a home station sends it."""

import os

# The portal's own version, apart from the station's (app/wbs/__init__.py). Released with the tag portal-v<version>.
__version__ = "0.1.0"

# What the People page and `python -m birdportal version` show. An :edge image is built with
# PORTAL_BUILD=edge.<short commit> and shows as "0.1.0-edge.da495c4"; a release or a local build shows the plain version.
version_label = __version__ + (f"-{os.environ['PORTAL_BUILD']}" if os.environ.get("PORTAL_BUILD") else "")
