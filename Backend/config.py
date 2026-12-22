"""Environment configuration helpers.

Secrets are never hardcoded: they come from the process environment or from
`Backend/.env` (loaded here so scripts and tests that import modules directly
see the same values as `uvicorn main:app`). See `Backend/.env.example`.
"""
import os

from dotenv import load_dotenv

load_dotenv()


def require_env(name: str) -> str:
    """Return a required environment variable or stop with a clear message."""
    value = (os.getenv(name) or "").strip()
    if not value:
        raise RuntimeError(
            f"Missing required environment variable {name}. "
            f"Copy Backend/.env.example to Backend/.env and set it."
        )
    return value
