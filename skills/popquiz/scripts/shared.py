"""Shared mode emits narrowly scoped queries for the signed-in Supabase connector.
Only this device's interruption state is persisted. No credentials or deck here.
"""
import random
import re
import sqlite3
import time
import uuid


def handle(root, args):
    project = (root / "shared-project").read_text().strip()
    if not re.fullmatch("[a-z0-9]{20}", project):
        raise SystemExit(
            "Shared mode paused or invalid project. Do not use the local deck."
        )

    def request(query):
        return {"pending": True, "project": project, "sql": query}

    with sqlite3.connect(root / "interruptions.sqlite3", timeout=10) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """create table if not exists timer(
          project text primary key, previous real, remaining real, cid integer,
          revision integer, missed integer default 0, pending text, answer text)"""
        )
        now = time.time()
        db.execute(
            "insert or ignore into timer(project,previous,remaining) values(?,?,?)",
            (project, now, random.randint(1800, 3600)),
        )
        prev, rem, cid, rev, missed, pending, answer = db.execute(
            "select previous,remaining,cid,revision,missed,pending,answer from timer where project=?",
            (project,),
        ).fetchone()

        def set_fields(fields, *values):
            db.execute(
                "update timer set " + fields + " where project=?", (*values, project)
            )

        op = args.action
        if op in ("teach", "gap"):
            label = args.value.strip()
            if not label or len(label) > 180 or chr(0) in label:
                raise ValueError("Use a short generic concept")
            encoded = label.encode().hex()
            return request(
                f"select popquiz_private.capture(convert_from(decode('{encoded}','hex'),'UTF8'),{str(op=='teach').lower()}) as card_id"
            )
        if op == "status":
            return request(
                """select (select count(*) from popquiz_private.reviews) as reviews,
              count(*) as cards,count(*) filter(where due_epoch is null) as untaught,
              count(*) filter(where due_epoch<=extract(epoch from now())) as due
              from popquiz_private.cards"""
            )
        if op == "bind":
            if cid is not None or args.cid <= 0 or args.rev < 0:
                raise ValueError("Invalid or existing lock")
            set_fields("cid=?,revision=?", args.cid, args.rev)
            return {"locked": args.cid}
        if op == "review":
            if not cid or int(args.value) != cid:
                raise ValueError("No matching lock")
            if args.issue and (missed or args.grade != "Again"):
                raise ValueError("Only diagnose first misses")
            metadata = args.grade + (":" + args.issue if args.issue else "")
            issue = f"'{args.issue}'" if args.issue else "null"
            if pending and answer != metadata:
                raise ValueError("Resolve the pending request first")
            rid = pending or str(uuid.uuid4())
            mark = args.grade
            if missed:
                mark = "RetryFail" if mark == "Again" else "RetryPass"
            set_fields("pending=?,answer=?", rid, metadata)
            return request(
                f"select '{rid}' as request_id,g.* from popquiz_private.assess({cid},{rev},'{mark}','{rid}',{issue}) g"
            )
        if op == "ack":
            if not pending or pending != args.rid or args.rev != rev + 1:
                raise ValueError("Receipt mismatch")
            if answer.split(":")[0] == "Again":
                set_fields("revision=?,missed=1,pending=null,answer=null", args.rev)
                return {"locked": cid, "missed": 1}
            set_fields(
                "cid=null,revision=null,missed=0,pending=null,answer=null,previous=?,remaining=?",
                now,
                random.randint(1800, 3600),
            )
            return {"passed": True}
        if op == "stale":
            if cid != args.cid or rev >= args.rev:
                raise ValueError("A newer server revision is required")
            set_fields(
                "cid=null,revision=null,missed=0,pending=null,answer=null,remaining=0"
            )
            return {"passed": False, "refresh": True}
        if cid:
            return {
                **request(
                    f"select * from popquiz_private.lesson({cid})"
                ),
                "locked": cid,
                "revision": rev,
                "missed": missed,
                "pending_grade": answer,
            }
        elapsed = now - prev
        rem -= elapsed if 0 < elapsed <= 600 else 0
        set_fields("previous=?,remaining=?", now, rem)
        if op == "check" and rem > 0:
            return {"locked": None}
        return request("select * from popquiz_private.lesson()")
