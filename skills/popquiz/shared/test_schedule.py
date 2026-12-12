"""Run on an isolated empty local Postgres instance via its private socket."""
import json, math, sys
from pathlib import Path
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
import psycopg
from fsrs import Card, Rating, Scheduler
from importlib.metadata import version

assert __debug__ and version("fsrs") == "6.3.4"
root = Path(__file__).resolve().parent
socket = Path(sys.argv[1])
assert socket.is_absolute() and (socket / ".s.PGSQL.5432").is_socket()
with psycopg.connect(
    host=str(socket), dbname="postgres", port=5432, autocommit=True
) as pg, pg.transaction(force_rollback=True):
    q = pg.execute
    assert q(
        "select inet_server_addr() is null and to_regnamespace('popquiz_private') is null"
    ).fetchone()[0]
    q((root / "schema.sql").read_text())
    q((root / "api.sql").read_text())
    clock = datetime(2026, 1, 1, 1, 2, 3, 456789, tzinfo=timezone.utc)
    c = Card(card_id=1, due=clock)
    s = Scheduler(desired_retention=0.9)
    count = 0
    for i in range(90):
        clock += timedelta(days=[0, 0, 1, 3, 17, 111][i % 6], seconds=100)
        for grade in Rating:
            for r in (0.0, 0.52, 0.999):
                with patch("fsrs.scheduler.random", return_value=r):
                    ref, _ = s.review_card(c, grade, review_datetime=clock)
                actual = Card.from_dict(
                    q(
                        "select popquiz_private.advance(%s,%s,%s,%s)",
                        (c.to_json(), int(grade), clock, r),
                    ).fetchone()[0]
                )
                assert all(
                    math.isclose(getattr(ref, k), getattr(actual, k), rel_tol=1e-12)
                    for k in ("difficulty", "stability")
                )
                assert (actual.state, actual.step, actual.due, actual.last_review) == (
                    ref.state,
                    ref.step,
                    ref.due,
                    ref.last_review,
                )
                count += 1
        c, _ = s.review_card(
            c, Rating([3, 3, 1, 2, 4, 3, 2, 3, 4][i % 9]), review_datetime=clock
        )
    print(count, "transitions matched py-fsrs")
    assert q("select popquiz_private.capture('Demo',false)").fetchone()[0] == 1
    assert not q("select * from popquiz_private.next_card()").fetchall()
    assert q("select popquiz_private.capture('demo',true)").fetchone()[0] == 1
    q("update popquiz_private.cards set due_epoch=1")
    assert q("select * from popquiz_private.next_card()").fetchone()[1] == "Demo"

    def grade(n, mark, k):
        return q(
            "select * from popquiz_private.grade(1,%s,%s,%s)",
            (n, mark, "aaaa0000-0000-4000-8000-00000000000" + str(k)),
        ).fetchone()

    result = grade(0, "Again", 1)
    assert result == grade(0, "Again", 1)
    for args in [(0, "Hard", 1), (0, "Good", 2), (1, "Easy", 3)]:
        try:
            with pg.transaction():
                grade(*args)
        except psycopg.errors.RaiseException:
            pass
        else:
            raise AssertionError("write should fail")
    assert grade(1, "RetryFail", 4)[2] == grade(2, "RetryPass", 5)[2] == result[2]
    assert q(
        "select count(*),count(*) filter(where affects_schedule) from popquiz_private.reviews"
    ).fetchone() == (3, 1)
    print("capture, due, stale and duplicate requests, retries passed")
    q((root / "learning.sql").read_text())
    q((root / "test_learning.sql").read_text())
    print("Learning checks passed")
