#!/usr/bin/env python3
"""Schema Helpers - Database schema inspection and manipulation utilities."""

from __future__ import annotations

import re
import sqlite3
from typing import List, Optional


class SchemaHelpers:
    """Helper methods for database schema operations."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def column_exists(self, table_name: str, column_name: str) -> bool:
        """Check if a column exists in a table."""
        cursor = self.conn.execute(f"PRAGMA table_info({table_name})")
        return any(row[1] == column_name for row in cursor.fetchall())

    def table_exists(self, table_name: str) -> bool:
        """Check if a table exists."""
        cursor = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        )
        return cursor.fetchone() is not None

    def get_tables(self) -> List[str]:
        """Get list of all tables in database."""
        cursor = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )
        return [row[0] for row in cursor.fetchall()]

    def get_columns(self, table_name: str) -> List[str]:
        """Get list of columns in a table."""
        cursor = self.conn.execute(f"PRAGMA table_info({table_name})")
        return [row[1] for row in cursor.fetchall()]

    @staticmethod
    def split_sql_statements(sql: str) -> List[str]:
        """Split SQL script into individual statements."""
        cleaned_lines = []
        for line in sql.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("--"):
                continue
            cleaned_lines.append(line)

        return [
            statement.strip()
            for statement in "\n".join(cleaned_lines).split(";")
            if statement.strip()
        ]

    @staticmethod
    def get_create_index_table(statement: str) -> Optional[str]:
        """Parse CREATE [UNIQUE] INDEX ... ON table_name(...) and return table name."""
        match = re.match(
            r"CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?[A-Za-z_][A-Za-z0-9_]*\s+ON\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(",
            statement,
            re.IGNORECASE | re.DOTALL,
        )
        return match.group(1) if match else None

    @staticmethod
    def is_alter_table_add_column(statement: str) -> Optional[tuple]:
        """Parse ALTER TABLE ADD COLUMN statement."""
        match = re.match(
            r"ALTER\s+TABLE\s+([A-Za-z_][A-Za-z0-9_]*)\s+ADD\s+COLUMN\s+([A-Za-z_][A-Za-z0-9_]*)\b",
            statement,
            re.IGNORECASE | re.DOTALL,
        )
        if match:
            return match.group(1), match.group(2)
        return None
