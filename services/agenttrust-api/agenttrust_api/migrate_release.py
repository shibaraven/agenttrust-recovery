"""Production migration job. Credentials go through libpq, never SQL/string interpolation."""
import os
import psycopg
from psycopg import sql
from operation_core.db import migrate


def main():
    # PGHOST, PGPORT, PGUSER, PGPASSWORD and PGDATABASE supply connection settings.
    password = os.environ["AGENTTRUST_APP_PASSWORD"]
    if not password:
        raise ValueError("AGENTTRUST_APP_PASSWORD must be non-empty")
    print(migrate(""))
    with psycopg.connect("", autocommit=True) as conn:
        conn.execute(sql.SQL("ALTER ROLE agenttrust_app PASSWORD {}").format(sql.Literal(password)))


if __name__ == "__main__":
    main()
