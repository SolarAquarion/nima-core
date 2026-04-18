"""nima.db schema migrations.

Standalone migration scripts live in this package as ``NNN_*.py`` modules,
each exposing a ``migrate(nima_db_path, dry_run)`` function. Because the
numeric-prefixed filenames are not valid Python identifiers, import them
via ``importlib.import_module`` — a runner that does so is added in a
follow-up change.
"""
