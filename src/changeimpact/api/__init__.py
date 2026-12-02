"""HTTP interface. See :mod:`changeimpact.api.app` for the security boundary."""

from changeimpact.api.app import app, create_app

__all__ = ["app", "create_app"]
