from uuid import uuid4

from psycopg.types.json import Jsonb


ROUND_SUMMARY = "id, run_id, capacity, state, created_by, created_at, completed_at"


def insert_round(conn, run_id, capacity, plan, actor_id):
    created = conn.execute(
        """INSERT INTO remeasurement_rounds(id,run_id,capacity,state,plan,created_by)
        VALUES (%s,%s,%s,'open',%s,%s)
        ON CONFLICT(run_id, capacity) DO NOTHING RETURNING id""",
        (uuid4(), run_id, capacity, Jsonb(plan), actor_id),
    ).fetchone()
    if created:
        return created, True
    existing = conn.execute(
        f"SELECT {ROUND_SUMMARY} FROM remeasurement_rounds WHERE run_id=%s AND capacity=%s",
        (run_id, capacity),
    ).fetchone()
    return existing, False


def retrieve_round(conn, round_id):
    return conn.execute(
        "SELECT * FROM remeasurement_rounds WHERE id=%s", (round_id,),
    ).fetchone()


def find_round(conn, run_id, capacity):
    return conn.execute(
        "SELECT * FROM remeasurement_rounds WHERE run_id=%s AND capacity=%s",
        (run_id, capacity),
    ).fetchone()


def list_rounds(conn, run_id, limit, offset):
    return conn.execute(
        f"SELECT {ROUND_SUMMARY} FROM remeasurement_rounds WHERE run_id=%s "
        "ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (run_id, limit, offset),
    ).fetchall()


def insert_return(conn, round_id, observation_id, minutes, note, actor_id):
    return conn.execute(
        """INSERT INTO remeasurement_returns
        (round_id,observation_id,remeasured_elapsed_minutes,note,submitted_by)
        VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING observation_id""",
        (round_id, observation_id, minutes, note, actor_id),
    ).fetchone()


def list_returns(conn, round_id):
    return conn.execute(
        """SELECT observation_id, remeasured_elapsed_minutes, note, submitted_by, created_at
        FROM remeasurement_returns WHERE round_id=%s ORDER BY created_at, observation_id""",
        (round_id,),
    ).fetchall()


def mark_complete(conn, round_id):
    conn.execute(
        "UPDATE remeasurement_rounds SET state='complete', completed_at=now() WHERE id=%s AND state='open'",
        (round_id,),
    )
