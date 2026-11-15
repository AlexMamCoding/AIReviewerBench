import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from aireviewarena.adapters.storage.filesystem import canonical


class RunDatabase:
    """Only the event-loop coordinator owns this connection; workers never receive it."""

    def __init__(self, path: Path):
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS tasks (
                task_id TEXT PRIMARY KEY, kind TEXT NOT NULL, paper_id TEXT NOT NULL,
                condition TEXT, replicate INTEGER NOT NULL, ordinal INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'planned', result TEXT, reason TEXT);
            CREATE TABLE IF NOT EXISTS attempts (
                attempt_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, status TEXT NOT NULL,
                reserved_usd REAL NOT NULL, cost_usd REAL, event TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS gates (paper_id TEXT PRIMARY KEY, decision TEXT NOT NULL);
        """)

    def close(self):
        self.connection.close()

    def add_tasks(self, tasks):
        self.connection.executemany(
            "INSERT OR IGNORE INTO tasks(task_id,kind,paper_id,condition,replicate,ordinal) "
            "VALUES(:task_id,:kind,:paper_id,:condition,:replicate,:ordinal)",
            tasks,
        )
        self.connection.commit()

    def tasks(self, kind=None):
        if kind:
            rows = self.connection.execute(
                "SELECT * FROM tasks WHERE kind=? ORDER BY ordinal", (kind,)
            )
        else:
            rows = self.connection.execute("SELECT * FROM tasks ORDER BY ordinal")
        return [dict(row) for row in rows]

    def status(self, task_id, status, result=None, reason=None):
        self.connection.execute(
            "UPDATE tasks SET status=?,result=?,reason=? WHERE task_id=?",
            (status, canonical(result) if result is not None else None, reason, task_id),
        )
        self.connection.commit()

    def gate(self, paper_id, decision):
        self.connection.execute("INSERT OR REPLACE INTO gates VALUES(?,?)", (paper_id, decision))
        self.connection.commit()

    def gates(self):
        return dict(self.connection.execute("SELECT paper_id,decision FROM gates"))

    def attempt(self, attempt_id, task_id, status, reserved, cost, event):
        self.connection.execute(
            "INSERT OR REPLACE INTO attempts VALUES(?,?,?,?,?,?)",
            (attempt_id, task_id, status, reserved, cost, canonical(event)),
        )
        self.connection.commit()

    def attempts(self):
        return [dict(r) for r in self.connection.execute("SELECT * FROM attempts ORDER BY rowid")]

    def committed_budget(self):
        row = self.connection.execute(
            "SELECT COALESCE(SUM(COALESCE(cost_usd,reserved_usd)),0) FROM attempts"
        ).fetchone()
        return row[0]

    def counts(self):
        return dict(self.connection.execute("SELECT status,COUNT(*) FROM tasks GROUP BY status"))


@contextmanager
def run_database(path):
    db = RunDatabase(path)
    try:
        yield db
    finally:
        db.close()


def decoded_result(task):
    return json.loads(task["result"]) if task["result"] is not None else None
