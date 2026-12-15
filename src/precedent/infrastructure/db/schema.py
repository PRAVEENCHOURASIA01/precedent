"""Programmatic access to the Alembic migrations shipped inside the package."""

from __future__ import annotations

from alembic.config import Config


def alembic_config(database_url: str) -> Config:
    """An Alembic config for ``database_url`` that works from any working directory.

    The migrations live in the installed package (``precedent.migrations``), so the CLI in a
    container image does not need ``alembic.ini``.
    """
    config = Config()
    config.set_main_option("script_location", "precedent:migrations")
    # ConfigParser interpolation treats '%' (common in URL-encoded passwords) specially.
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return config
