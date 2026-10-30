"""Seeding a database frozen at an old schema through today's repositories.

Upgrade tests stop at an old version and seed it with the current code. Since v14 the contact
repository also writes ``website_identity``; the column is added here only so that seeding works.
The v14 rebuild does not read it, so the upgrade under test is the real one (a pure pre-v14
database, seeded with raw SQL, is covered by tests/website/test_migration.py).
"""

import sqlite3


def allow_current_contact_writes(connection: sqlite3.Connection) -> None:
    connection.execute("ALTER TABLE contacts ADD COLUMN website_identity TEXT")
