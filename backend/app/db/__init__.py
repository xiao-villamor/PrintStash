"""Database access. Importing it selects the SQLite dialect of the process."""

from app.db.sqlite_dialect import register

register()
