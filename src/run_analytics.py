"""Execute Part C analytics queries against the SQLite warehouse."""

from __future__ import annotations

import sqlite3
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "output" / "warehouse.db"
SQL_PATH = PROJECT_ROOT / "sql" / "analytics.sql"


def run_queries(db_path: Path = DB_PATH, sql_path: Path = SQL_PATH) -> None:
    sql_text = sql_path.read_text(encoding="utf-8")
    statements = [s.strip() for s in sql_text.split(";") if s.strip() and not all(
        line.strip().startswith("--") or not line.strip()
        for line in s.strip().splitlines()
    )]

    conn = sqlite3.connect(db_path)
    try:
        query_idx = 0
        for stmt in statements:
            cur = conn.execute(stmt)
            if cur.description is None:
                continue
            query_idx += 1
            cols = [desc[0] for desc in cur.description]
            rows = cur.fetchall()
            print(f"\n=== Query {query_idx} ===")
            print(" | ".join(cols))
            print("-" * (len(" | ".join(cols)) + 4))
            for row in rows:
                print(" | ".join(str(v) for v in row))
    finally:
        conn.close()


if __name__ == "__main__":
    run_queries()
