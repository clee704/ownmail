"""Let browsers keep scripts and stylesheets until they change."""

import functools
import hashlib
import os
from pathlib import Path

from flask import request


@functools.cache
def _digest(path, modified, size):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:12]


def _version(app, filename):
    path = os.path.join(app.static_folder, filename)
    info = os.stat(path)
    return _digest(path, info.st_mtime_ns, info.st_size)


def register_static_versions(app):
    """Put the version of a file in its URL, and mark the response of that URL as unchanging."""

    @app.url_defaults
    def add_version(endpoint, values):
        if endpoint == "static":
            values.setdefault("v", _version(app, values["filename"]))

    @app.after_request
    def keep_version(response):
        # A page from before an update can ask for the old version of a file that is already new.
        if (
            request.endpoint == "static"
            and request.method in ("GET", "HEAD")  # OPTIONS succeeds without a file
            and response.status_code in (200, 304)
            and request.args.get("v") == _version(app, request.view_args["filename"])
        ):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response
