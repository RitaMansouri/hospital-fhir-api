"""Opens the database with SQLAlchemy, as in the class tutorial, and creates the tables."""

from pathlib import Path

from sqlalchemy import create_engine, text

# __file__ is this file (app/database.py), so .parent.parent is the project folder
PROJECT_FOLDER = Path(__file__).resolve().parent.parent
DATABASE_FILE = PROJECT_FOLDER / "database" / "hospital.db"
SCHEMA_FILE = PROJECT_FOLDER / "database" / "schema.sql"

# The engine knows where the database is. SQLite creates the file if it does not exist.
engine = create_engine(f"sqlite:///{DATABASE_FILE}")


def open_connection():
    """Open one connection to the database."""
    connection = engine.connect()
    # SQLite only checks the links between tables if we ask for it
    connection.execute(text("PRAGMA foreign_keys = ON"))
    connection.commit()
    return connection


def create_tables():
    """Run schema.sql. Tables that already exist are left untouched."""
    with engine.connect() as connection:
        # text() runs one SQL command at a time. executescript runs the whole file.
        connection.connection.executescript(SCHEMA_FILE.read_text(encoding="utf-8"))


def get_connection():
    """Give one connection to each API request, and close it afterwards."""
    connection = open_connection()
    try:
        yield connection
    finally:
        connection.close()


def read_rows(connection, sql, values=None):
    """Run a SELECT and return a list of dictionaries, one per row."""
    result = connection.execute(text(sql), values or {})
    return [dict(row) for row in result.mappings()]


def read_one(connection, sql, values=None):
    """Run a SELECT and return the first row, or None if there is no row."""
    rows = read_rows(connection, sql, values)
    return rows[0] if rows else None


def insert_row(connection, table, row):
    """Insert a dictionary: its keys are the columns, its values are the data."""
    columns = ", ".join(row)
    # ":name" marks the place of a value. SQLAlchemy fills it safely (no SQL injection).
    places = ", ".join(f":{column}" for column in row)
    connection.execute(text(f"INSERT INTO {table} ({columns}) VALUES ({places})"), row)
