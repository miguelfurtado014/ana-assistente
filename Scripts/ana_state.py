"""Estado local da conversa, rotina e diagnóstico."""

import json
import os
import sqlite3
from contextlib import closing
from datetime import timedelta
from pathlib import Path


def state_path():
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return local / "Friday" / "Estado.sqlite3"


class StateStore:
    def __init__(self, path):
        self.path = path

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path)
        try:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS pendencia (id INTEGER PRIMARY KEY, dados TEXT)")
                db.execute(
                    "CREATE TABLE IF NOT EXISTS rotina (dia TEXT PRIMARY KEY, estado TEXT NOT NULL, "
                    "tentativas INTEGER NOT NULL, instante REAL NOT NULL)"
                )
                db.execute("CREATE TABLE IF NOT EXISTS diagnostico (id INTEGER PRIMARY KEY, etapa TEXT, tipo TEXT, codigo INTEGER)")
        except sqlite3.Error:
            db.close()
            raise
        return db

    def pending(self):
        if not self.path.exists():
            return None
        with closing(self.connect()) as db:
            row = db.execute("SELECT dados FROM pendencia WHERE id=1").fetchone()
        return json.loads(row[0]) if row else None

    def save_pending(self, value):
        with closing(self.connect()) as db, db:
            if value is None:
                db.execute("DELETE FROM pendencia WHERE id=1")
            else:
                db.execute("INSERT OR REPLACE INTO pendencia VALUES (1, ?)", (json.dumps(value, ensure_ascii=False),))

    def report(self, stage, error):
        try:
            with closing(self.connect()) as db, db:
                code = getattr(error, "winerror", None) or getattr(error, "errno", None)
                db.execute("INSERT INTO diagnostico(etapa,tipo,codigo) VALUES (?, ?, ?)",
                           (stage, type(error).__name__, code))
                db.execute("DELETE FROM diagnostico WHERE id <= (SELECT MAX(id) - 100 FROM diagnostico)")
        except (OSError, sqlite3.Error):
            pass

    def claim_morning(self, now, *, due=False, legacy_done=False):
        day, instant = now.date().isoformat(), now.timestamp()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT estado,tentativas,instante FROM rotina WHERE dia=?", (day,)).fetchone()
            if row:
                status, attempts, previous = row
                wait = timedelta(minutes=10 if status == "executando" else 5).total_seconds()
                if status == "concluida" or attempts >= 3 or instant < previous + wait:
                    return None
            else:
                if not due or legacy_done:
                    return None
                attempts = 0
            attempt = attempts + 1
            db.execute("INSERT OR REPLACE INTO rotina VALUES (?, 'executando', ?, ?)", (day, attempt, instant))
            return attempt

    def finish_morning(self, day, attempt, now, *, success):
        with closing(self.connect()) as db, db:
            db.execute("UPDATE rotina SET estado=?, instante=? WHERE dia=? AND tentativas=? AND estado='executando'",
                       ("concluida" if success else "falhou", now.timestamp(), day.isoformat(), attempt))
