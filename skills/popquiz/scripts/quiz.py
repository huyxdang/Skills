"""Select one deck backend before opening any local deck."""
import argparse
import json
import os
import random
import sqlite3
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from fsrs import Card, Rating, Scheduler

ROOT = Path.home() / ".codex" / "popquiz"
SCHED = Scheduler(desired_retention=0.9)


def run(db, action, value=None, grade=None, now=None):
    now = now or datetime.now(timezone.utc)
    ts = now.timestamp()
    db.row_factory = sqlite3.Row
    db.execute("BEGIN IMMEDIATE")
    db.execute(
        """CREATE TABLE IF NOT EXISTS cards(
        id INTEGER PRIMARY KEY, concept TEXT UNIQUE COLLATE NOCASE,
        card TEXT, due REAL)"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS reviews(
        id INTEGER, time REAL, rating TEXT, passed INTEGER)"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS gate(
        singleton INTEGER PRIMARY KEY, previous REAL, remaining REAL,
        locked INTEGER, missed INTEGER DEFAULT 0)"""
    )
    db.execute(
        "INSERT OR IGNORE INTO gate VALUES(1,?,?,NULL,0)",
        (ts, random.randint(1800, 3600)),
    )
    gate = db.execute("SELECT * FROM gate").fetchone()
    locked = gate["locked"]
    if action in ("gap", "teach"):
        concept = value.strip()
        if not concept or len(concept) > 180:
            raise ValueError("Use a short generic concept label")
        db.execute("INSERT OR IGNORE INTO cards(concept) VALUES(?)", (concept,))
        if action == "teach":
            due = now + timedelta(minutes=10)
            db.execute(
                "UPDATE cards SET card=?,due=? WHERE concept=? AND card IS NULL",
                (Card(due=due).to_json(), due.timestamp(), concept),
            )
        return {"saved": concept}
    if action == "status":
        return {
            "locked": locked,
            "reviews": db.execute("SELECT count(*) FROM reviews").fetchone()[0],
            "cards": [
                dict(r)
                for r in db.execute(
                    "SELECT id,concept,datetime(due,'unixepoch') AS due_utc FROM cards"
                )
            ],
        }
    if action == "review":
        if locked is None or int(value) != locked:
            raise ValueError("No matching lock")
        rating = Rating[grade]
        if not gate["missed"]:
            raw = db.execute("SELECT card FROM cards WHERE id=?", (locked,)).fetchone()[
                0
            ]
            card, _ = SCHED.review_card(
                Card.from_json(raw), rating, review_datetime=now
            )
            db.execute(
                "UPDATE cards SET card=?,due=? WHERE id=?",
                (card.to_json(), card.due.timestamp(), locked),
            )
        passed = rating != Rating.Again
        db.execute(
            "INSERT INTO reviews VALUES(?,?,?,?)",
            (locked, ts, grade if not gate["missed"] else "retry", passed),
        )
        if passed:
            db.execute(
                "UPDATE gate SET locked=NULL,missed=0,previous=?,remaining=?",
                (ts, random.randint(1800, 3600)),
            )
            return {
                "passed": True,
                "scheduled_as": "Again" if gate["missed"] else grade,
            }
        db.execute("UPDATE gate SET missed=1")
    if locked is None:
        elapsed = ts - gate["previous"]
        remaining = gate["remaining"] - (elapsed if 0 < elapsed <= 600 else 0)
        db.execute("UPDATE gate SET previous=?,remaining=?", (ts, remaining))
        if remaining <= 0 or action == "now":
            row = db.execute(
                "SELECT id FROM cards WHERE due<=? ORDER BY random() LIMIT 1", (ts,)
            ).fetchone()
            if row:
                locked = row[0]
                db.execute("UPDATE gate SET locked=?", (locked,))
    if locked is None:
        return {"locked": None}
    return dict(
        db.execute(
            """SELECT locked,concept,missed FROM gate
                            JOIN cards ON cards.id=gate.locked"""
        ).fetchone()
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("check", "status", "now", "gap", "teach", "review"):
        p = sub.add_parser(name)
        if name in ("gap", "teach", "review"):
            p.add_argument("value")
        if name == "review":
            p.add_argument("grade", choices=[r.name for r in Rating])
            p.add_argument("--issue", choices=["confusion","units","causality","overgeneralization","procedure","boundary"])
    for name in ("bind", "ack", "stale"):
        cmd = sub.add_parser(name)
        if name == "ack":
            cmd.add_argument("rid")
        else:
            cmd.add_argument("cid", type=int)
        cmd.add_argument("rev", type=int)
    os.umask(0o077)
    args = parser.parse_args()
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.path.lexists(ROOT / "shared-project"):
        from shared import handle

        print(json.dumps(handle(ROOT, args), ensure_ascii=False))
        sys.exit(0)
    if args.action in ("bind", "ack", "stale"):
        parser.error("Shared mode required")
    if vars(args).pop("issue", None):
        parser.error("Issue tracking requires shared mode")
    with sqlite3.connect(ROOT / "reviews.sqlite3", timeout=10) as db:
        print(json.dumps(run(db, **vars(args)), ensure_ascii=False))
