from src.database import pool
from src.domain import calibration, sampling
from src.enums import Verdict
from src.errors import Problem
from src.models import audit, remeasurement, reviews, runs


def _approved_run(conn, run_id):
    run = runs.retrieve(conn, run_id)
    if run is None:
        raise Problem(404, "run_missing", "Run was not found.")
    if run["state"] != "succeeded":
        raise Problem(409, "run_not_succeeded", "Remeasurement needs a succeeded run.")
    review = reviews.retrieve(conn, run_id)
    if review is None or review["verdict"] != Verdict.APPROVE:
        raise Problem(409, "release_not_approved", "Publication requires reviewer approval.")
    return run


def open_round(run_id, capacity, actor_id):
    with pool.connection() as conn:
        run = _approved_run(conn, run_id)
        existing = remeasurement.find_round(conn, run_id, capacity)
        if existing is not None:
            # Already issued orders remain valid; return the same round.
            return remeasurement.retrieve_round(conn, existing["id"]), False
        threshold = run["report"]["diagnostics"]["threshold_minutes"]
        plan = sampling.design(
            run["report"]["artifact"]["records"], capacity, str(run_id), threshold,
        )
        round_row, created = remeasurement.insert_round(conn, run_id, capacity, plan, actor_id)
        if created:
            audit.record(conn, actor_id, "remeasurement.round_opened", round_row["id"],
                         {"run_id": str(run_id), "capacity": capacity})
        return remeasurement.retrieve_round(conn, round_row["id"]), True


def list_rounds(run_id, limit, offset):
    with pool.connection() as conn:
        _approved_run(conn, run_id)
        return remeasurement.list_rounds(conn, run_id, limit, offset)


def detail(run_id, round_id):
    with pool.connection() as conn:
        _approved_run(conn, run_id)
        round_row = remeasurement.retrieve_round(conn, round_id)
        if round_row is None or round_row["run_id"] != run_id:
            raise Problem(404, "round_missing", "Remeasurement round was not found.")
        return round_row


def submit_return(run_id, round_id, data, actor_id):
    with pool.connection() as conn:
        _approved_run(conn, run_id)
        round_row = remeasurement.retrieve_round(conn, round_id)
        if round_row is None or round_row["run_id"] != run_id:
            raise Problem(404, "round_missing", "Remeasurement round was not found.")
        issued = {order["observation_id"] for order in round_row["plan"]["orders"]}
        if data.observation_id not in issued:
            raise Problem(422, "order_not_issued",
                          "This observation has no order in the issued round.")
        saved = remeasurement.insert_return(
            conn, round_id, data.observation_id,
            data.remeasured_elapsed_minutes, data.note, actor_id,
        )
        if saved is not None:
            audit.record(conn, actor_id, "remeasurement.return_accepted", round_id,
                         {"observation_id": data.observation_id})
        accepted_rows = remeasurement.list_returns(conn, round_id)
        accepted_ids = {row["observation_id"] for row in accepted_rows}
        if issued and issued <= accepted_ids and round_row["state"] == "open":
            remeasurement.mark_complete(conn, round_id)
            audit.record(conn, actor_id, "remeasurement.round_completed", round_id, {})
        round_row = remeasurement.retrieve_round(conn, round_id)
        return round_row, saved is not None


def results(run_id, round_id):
    with pool.connection() as conn:
        _approved_run(conn, run_id)
        round_row = remeasurement.retrieve_round(conn, round_id)
        if round_row is None or round_row["run_id"] != run_id:
            raise Problem(404, "round_missing", "Remeasurement round was not found.")
        stored = remeasurement.list_returns(conn, round_id)
    confirmations = [
        {"observation_id": row["observation_id"],
         "remeasured_elapsed_minutes": float(row["remeasured_elapsed_minutes"])}
        for row in stored
    ]
    return calibration.calibrate(round_row["plan"], confirmations)
