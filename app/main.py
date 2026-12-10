"""ASGI entrypoint.

Re-exports the application built by :func:`app.api.routes.create_app` so the
service can be served with either module path::

    uvicorn app.main:app
    uvicorn app.api.routes:app
"""

from .api.routes import app, create_app

__all__ = ["app", "create_app"]
