"""ASGI entry point: `uvicorn web.server:app`. All configuration comes from environment variables
(see web/settings.py and deploy/env.example)."""
from web.app import create_app
from web.logs import configure_logging
from web.settings import Settings

configure_logging()
app = create_app(Settings.from_env())
