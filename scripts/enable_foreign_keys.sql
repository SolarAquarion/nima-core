-- Enable foreign key enforcement
PRAGMA foreign_keys = ON;

-- Verify it's enabled
PRAGMA foreign_keys; -- Should return 1

-- Verify referential integrity
PRAGMA foreign_key_check;
