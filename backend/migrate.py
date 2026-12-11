"""Idempotent Phase 1 database migration entry point."""
from .db import backup_database, init_db


def main():
    backup = backup_database()
    init_db()
    print(f"Database backup: {backup}")
    print("Database migration completed.")


if __name__ == "__main__":
    main()
