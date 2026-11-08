"""Project package.

Development and CI install ``mysqlclient``, a driver that compiles against
the MySQL client library. Some hosts (Render's native Python runtime among
them) ship no MySQL headers, so deployments can set
``DJANGO_DB_DRIVER=pymysql`` to use the pure-Python driver instead. Django
talks to the same MySQL backend either way; nothing else changes.
"""
import os
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - python-dotenv is a requirement
    pass
else:
    # Imported before settings, so read .env here too: the switch has to be
    # visible before Django picks a backend.
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")

if os.environ.get("DJANGO_DB_DRIVER", "").strip().lower() == "pymysql":
    import pymysql

    pymysql.install_as_MySQLdb()
