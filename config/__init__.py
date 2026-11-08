"""Project package.

``mysqlclient`` is a compiled driver: Django's preferred MySQL backend, but
one that needs MySQL headers at install time. Hosts such as Render's native
Python runtime have none, so the packaged requirements carry the pure-Python
``PyMySQL`` instead and this module aliases it as ``MySQLdb`` when the C
driver is unavailable.

Locally, where ``mysqlclient`` is installed, it keeps being used. Set
``DJANGO_DB_DRIVER=pymysql`` to force the pure-Python driver (the deploy
blueprint does this explicitly).
"""
import os
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - python-dotenv is a requirement
    pass
else:
    # Imported before settings, so read .env here too: the choice of driver
    # has to be made before Django loads its backend.
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")

_use_pymysql = os.environ.get("DJANGO_DB_DRIVER", "").strip().lower() == "pymysql"

if not _use_pymysql:
    try:
        import MySQLdb  # noqa: F401  (mysqlclient)
    except ImportError:
        _use_pymysql = True

if _use_pymysql:
    import pymysql

    pymysql.install_as_MySQLdb()
