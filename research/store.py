import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import time
from uuid import uuid4

from research.contracts import ResearchRequest

TERMINAL = {"completed", "partial", "failed"}


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store:
    def __init__(self, folder: Path):
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / "research.sqlite"
        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, input TEXT NOT NULL, status TEXT NOT NULL,
                    created_at TEXT NOT NULL, parent_id TEXT REFERENCES runs(id),
                    clarification TEXT, answer TEXT, result TEXT, deadline REAL
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES runs(id),
                    kind TEXT NOT NULL, data TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_run ON events(run_id, id);
                CREATE INDEX IF NOT EXISTS runs_status ON runs(status);
                CREATE TABLE IF NOT EXISTS calls (
                    run_id TEXT NOT NULL REFERENCES runs(id), key TEXT NOT NULL,
                    role TEXT NOT NULL, name TEXT NOT NULL, input_hash TEXT NOT NULL,
                    status TEXT NOT NULL, result TEXT, error TEXT, started REAL NOT NULL,
                    elapsed_ms INTEGER, reserved INTEGER NOT NULL, input_tokens INTEGER,
                    output_tokens INTEGER, PRIMARY KEY(run_id, key)
                );
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, sha256 TEXT NOT NULL,
                    created_at TEXT NOT NULL, chunks INTEGER NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS passages USING fts5(
                    doc_id UNINDEXED, locator UNINDEXED, body UNINDEXED, terms
                );
                CREATE TABLE IF NOT EXISTS preferences (
                    topic TEXT PRIMARY KEY, note TEXT NOT NULL, updated_at TEXT NOT NULL
                );
            """)

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db

    @staticmethod
    def _event(db, run_id, kind, data):
        db.execute(
            "INSERT INTO events(run_id,kind,data,created_at) VALUES (?,?,?,?)",
            (run_id, kind, json.dumps(data, ensure_ascii=False), utc_now()),
        )

    def event(self, run_id, kind, **data):
        with self.db() as db:
            self._event(db, run_id, kind, data)

    def create(self, request: ResearchRequest, parent_id: str | None = None):
        run_id = str(uuid4())
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            count = db.execute(
                "SELECT count(*) FROM runs WHERE status IN ('queued','running','waiting')"
            ).fetchone()[0]
            if count >= 40:
                raise OverflowError
            for doc_id in request.document_ids:
                if not db.execute("SELECT 1 FROM documents WHERE id=?", (doc_id,)).fetchone():
                    raise ValueError("Unknown document")
            db.execute(
                "INSERT INTO runs(id,input,status,created_at,parent_id) VALUES (?,?,?,?,?)",
                (run_id, request.model_dump_json(), "queued", utc_now(), parent_id),
            )
            self._event(db, run_id, "queued", {})
        return self.run(run_id)

    def run(self, run_id):
        with self.db() as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            return None
        run = dict(row)
        for key in ("input", "result"):
            if run[key] is not None:
                run[key] = json.loads(run[key])
        return run

    def runs(self, limit=20):
        with self.db() as db:
            rows = db.execute(
                "SELECT id,input,status,created_at FROM runs ORDER BY rowid DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            {
                "id": row["id"],
                "question": json.loads(row["input"])["question"],
                "status": row["status"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def pending(self):
        with self.db() as db:
            return [
                row["id"]
                for row in db.execute(
                    "SELECT id FROM runs WHERE status IN ('queued','running') ORDER BY rowid"
                )
            ]

    def start(self, run_id):
        with self.db() as db:
            db.execute("UPDATE runs SET status='running' WHERE id=?", (run_id,))
            self._event(db, run_id, "running", {})

    def waiting(self, run_id, question):
        with self.db() as db:
            db.execute(
                "UPDATE runs SET status='waiting', clarification=?, answer=NULL WHERE id=?",
                (question, run_id),
            )
            self._event(db, run_id, "waiting", {"question": question})

    def answer(self, run_id, answer):
        with self.db() as db:
            changed = db.execute(
                "UPDATE runs SET status='queued', answer=? WHERE id=? AND status='waiting'",
                (answer, run_id),
            ).rowcount
            if changed:
                self._event(db, run_id, "resumed", {})
            return bool(changed)

    def finish(self, run_id, status, result=None):
        with self.db() as db:
            db.execute(
                "UPDATE runs SET status=?, result=? WHERE id=?",
                (status, json.dumps(result, ensure_ascii=False) if result else None, run_id),
            )
            self._event(db, run_id, status, {})

    def deadline(self, run_id, seconds):
        with self.db() as db:
            db.execute(
                "UPDATE runs SET deadline=coalesce(deadline,?) WHERE id=?",
                (time() + seconds, run_id),
            )
            return db.execute("SELECT deadline FROM runs WHERE id=?", (run_id,)).fetchone()[0]

    def event_batch(self, run_id, cursor):
        with self.db() as db:
            # Read the status and the event page from the same WAL snapshot.
            db.execute("BEGIN")
            status = db.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()[0]
            rows = db.execute(
                "SELECT id,kind,data,created_at FROM events WHERE run_id=? AND id>? "
                "ORDER BY id LIMIT 100",
                (run_id, cursor),
            ).fetchall()
        return status, [dict(row) | {"data": json.loads(row["data"])} for row in rows]

    def reserve(self, run_id, key, role, name, payload, tokens, max_steps, max_tokens):
        digest = hashlib.sha256(payload.encode()).hexdigest()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM calls WHERE run_id=? AND key=?", (run_id, key)
            ).fetchone()
            if row:
                if row["input_hash"] != digest:
                    raise RuntimeError("Journal input changed for a checkpointed call")
                return dict(row)
            count, used = db.execute(
                "SELECT count(*),coalesce(sum(coalesce(output_tokens,reserved)),0) "
                "FROM calls WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if count >= max_steps or used + tokens > max_tokens:
                return {"status": "rejected", "error": "budget_exhausted"}
            db.execute(
                "INSERT INTO calls(run_id,key,role,name,input_hash,status,started,reserved) "
                "VALUES (?,?,?,?,?,'started',?,?)",
                (run_id, key, role, name, digest, time(), tokens),
            )
        return None

    def complete_call(self, run_id, key, value, error, ms, usage):
        with self.db() as db:
            db.execute(
                "UPDATE calls SET status=?,result=?,error=?,elapsed_ms=?,input_tokens=?,"
                "output_tokens=? WHERE run_id=? AND key=?",
                ("failed" if error else "ok", value, error, ms, *usage, run_id, key),
            )
            self._event(db, run_id, "call", {"key": key, "error": error, "elapsed_ms": ms})

    def calls(self, run_id):
        with self.db() as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT run_id,key,role,name,input_hash,status,error,started,elapsed_ms,"
                    "reserved,input_tokens,output_tokens FROM calls WHERE run_id=? ORDER BY rowid",
                    (run_id,),
                )
            ]

    def preference(self, topic):
        with self.db() as db:
            row = db.execute("SELECT note FROM preferences WHERE topic=?", (topic,)).fetchone()
            return row["note"] if row else ""

    def save_preference(self, topic, note):
        with self.db() as db:
            db.execute(
                "INSERT INTO preferences VALUES (?,?,?) ON CONFLICT(topic) DO UPDATE SET "
                "note=excluded.note,updated_at=excluded.updated_at",
                (topic, note, utc_now()),
            )

    def documents(self):
        with self.db() as db:
            return [
                dict(row)
                for row in db.execute("SELECT * FROM documents ORDER BY rowid DESC LIMIT 100")
            ]
