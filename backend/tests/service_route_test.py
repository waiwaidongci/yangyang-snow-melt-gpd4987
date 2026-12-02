"""Service + route tests with in-memory stubs for psycopg, redis and PyJWT.

The domain math (numpy/scipy) is real; only the database, cache and JWT layers
are faked so the orchestration and HTTP wiring can run without PostgreSQL.
"""
import importlib
import sys
import types
from pathlib import Path
from uuid import uuid4

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))


# --------------------------------------------------------------------------- #
# External dependency stubs, installed before importing application modules.
# --------------------------------------------------------------------------- #
def install_stubs():
    psycopg = types.ModuleType("psycopg")
    psycopg.OperationalError = type("OperationalError", (Exception,), {})
    rows_mod = types.ModuleType("psycopg.rows")
    rows_mod.dict_row = lambda cur: None
    psycopg.rows = rows_mod
    psycopg_types = types.ModuleType("psycopg.types")
    jsonb_mod = types.ModuleType("psycopg.types.json")

    class Jsonb:
        def __init__(self, value):
            self.value = value

    jsonb_mod.Jsonb = Jsonb
    psycopg_types.json = jsonb_mod
    psycopg.types = psycopg_types
    pool_mod = types.ModuleType("psycopg_pool")

    class PoolTimeout(Exception):
        pass

    class FakePool:
        def __init__(self, *args, **kwargs):
            pass

        def open(self, wait=False):
            pass

        def close(self):
            pass

        def connection(self):
            from tests.fake_store import store
            return store.connection()

    pool_mod.ConnectionPool = FakePool
    pool_mod.PoolTimeout = PoolTimeout
    sys.modules.update({
        "psycopg": psycopg, "psycopg.rows": rows_mod,
        "psycopg.types": psycopg_types, "psycopg.types.json": jsonb_mod,
        "psycopg_pool": pool_mod,
    })

    redis_mod = types.ModuleType("redis")

    class RedisError(Exception):
        pass

    class FakeRedis:
        def __init__(self, *args, **kwargs):
            pass

        @classmethod
        def from_url(cls, *args, **kwargs):
            return cls()

        def ping(self):
            return True

        def close(self):
            pass

        def pipeline(self):
            class Pipe:
                def lpush(self, *a):
                    return self

                def ltrim(self, *a):
                    return self

                def execute(self):
                    return []

            return Pipe()

        def blpop(self, *a, **k):
            return None

        def eval(self, *a):
            return 1

    redis_mod.Redis = FakeRedis
    redis_mod.RedisError = RedisError
    redis_exc = types.ModuleType("redis.exceptions")
    redis_exc.RedisError = RedisError
    redis_mod.exceptions = redis_exc
    sys.modules["redis"] = redis_mod
    sys.modules["redis.exceptions"] = redis_exc

    jwt_mod = types.ModuleType("jwt")

    class InvalidTokenError(Exception):
        pass

    jwt_mod.encode = lambda payload, secret, algorithm=None: "token"
    jwt_mod.decode = lambda token, secret, issuer=None, algorithms=None, options=None: {"sub": USER_ID}
    jwt_mod.InvalidTokenError = InvalidTokenError
    sys.modules["jwt"] = jwt_mod


USER_ID = str(uuid4())
REVIEWER_ID = str(uuid4())


def check(condition, message):
    if not condition:
        raise AssertionError(message)
    print(f"  ok - {message}")


def main():
    install_stubs()

    # Reset the in-memory store and seed an approved succeeded run.
    from tests import fake_store
    from src.domain import algorithm
    from src.domain.contract import Parameters
    from src.domain.fixture import sample_rows

    fake_store.reset()
    rows = sample_rows()
    result = algorithm.evaluate(rows, Parameters())
    threshold = result["diagnostics"]["threshold_minutes"]
    run_id = uuid4()
    dataset_id = uuid4()
    fake_store.seed_run(run_id, dataset_id, rows, result, approved=True,
                        actor=USER_ID)

    from src.services import remeasurement as svc
    from src.schemas.remeasurement import ReturnInput

    # Open a round; reopening with the same capacity returns the same orders.
    round_row, created = svc.open_round(run_id, 30, USER_ID)
    check(created, "first open creates the round")
    again, created_again = svc.open_round(run_id, 30, USER_ID)
    check(not created_again and again["id"] == round_row["id"],
          "re-requesting an issued round reuses existing orders")
    plan = round_row["plan"]
    check(plan["threshold_minutes"] == threshold, "threshold is stored and readable")
    check(len(plan["orders"]) == 30, "capacity bounds distinct orders")
    check(all(obs in plan["inclusion_probabilities"] for obs in
              [r["id"] for r in rows]), "inclusion probabilities readable for every observation")

    # Submit every return, including one duplicate retry.
    orders = plan["orders"]
    for index, order in enumerate(orders):
        value = threshold + 5.0 if order["strand"] == "focus" else \
            (threshold + 3.0 if index % 2 else threshold - 4.0)
        svc.submit_return(
            run_id, round_row["id"],
            ReturnInput(observation_id=order["observation_id"],
                        remeasured_elapsed_minutes=round(value, 3)),
            USER_ID,
        )
    # Round should auto-complete on the final unique return.
    completed, stored = svc.submit_return(
        run_id, round_row["id"],
        ReturnInput(observation_id=orders[0]["observation_id"],
                    remeasured_elapsed_minutes=999.0),
        USER_ID,
    )
    check(not stored, "a late retry is not stored twice")
    check(completed["state"] == "complete", "round completes once every order is back")

    calibrated = svc.results(run_id, round_row["id"])
    check(calibrated["complete"], "results report a complete round")
    check(not any(item["reason"] == "order_not_issued" for item in calibrated["rejected"]),
          "all returns matched issued orders")
    check(0.0 < calibrated["tail_rate"] < 1.0, "calibrated tail rate is a proportion")
    check(calibrated["coverage_population"] == "all_sectors",
          "no sector held when every sector received a random draw")

    # A second round with capacity only covering focus orders holds sectors.
    focus_count = plan["strands"]["focus"]["eligible"]
    held_round, _ = svc.open_round(run_id, focus_count, USER_ID)
    check(set(held_round["plan"]["held_sectors"]) == {f"JH-{i}" for i in range(1, 7)},
          "sectors with zero random inclusion are held from tail-rate release")
    partial = svc.results(run_id, held_round["id"])
    check(partial["partial"] and partial["held_sectors"], "results flag held sectors")
    for sector in partial["sectors"]:
        if sector["held"]:
            check(sector["tail_rate"] is None and sector["estimator"] == "withheld",
                  f"held sector {sector['ramp_sector']} withholds its tail rate")

    # An unapproved run cannot open a round.
    bad_run = uuid4()
    fake_store.seed_run(bad_run, uuid4(), rows, result, approved=False, actor=USER_ID)
    from src.errors import Problem
    try:
        svc.open_round(bad_run, 10, USER_ID)
        raise AssertionError("unapproved run should be rejected")
    except Problem as error:
        check(error.status == 409, "unapproved run raises 409")

    # HTTP route wiring builds and serializes correctly via TestClient.
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.routes import remeasurement as route
    from src.security import current_user

    app = FastAPI()
    app.include_router(route.router, prefix="/api")

    @app.middleware("http")
    async def fake_request_context(request, call_next):
        request.state.request_id = "test-request"
        return await call_next(request)

    app.add_exception_handler(
        Problem, __import__("src.errors", fromlist=["problem_response"]).problem_response)
    # Bypass JWT/DB user lookup; the stubbed service layer still runs for real.
    app.dependency_overrides[current_user] = lambda: {
        "id": USER_ID, "username": "analyst", "role": "analyst"}
    client = TestClient(app)
    response = client.get(f"/api/runs/{run_id}/remeasurement-rounds")
    check(response.status_code == 200, "list rounds endpoint responds")
    detail_response = client.get(f"/api/runs/{run_id}/remeasurement-rounds/{round_row['id']}")
    check(detail_response.status_code == 200
          and detail_response.json()["plan"]["threshold_minutes"] == threshold,
          "round detail reads back threshold over HTTP")
    results_response = client.get(
        f"/api/runs/{run_id}/remeasurement-rounds/{round_row['id']}/results")
    payload = results_response.json()
    check(results_response.status_code == 200 and payload["tail_rate"] == calibrated["tail_rate"],
          "results endpoint returns the calibrated tail rate")

    # POST opens a round through the query parameter and serializes the plan.
    post_response = client.post(
        f"/api/runs/{run_id}/remeasurement-rounds", params={"capacity": 18})
    check(post_response.status_code == 201
          and len(post_response.json()["plan"]["orders"]) <= 18,
          "POST open-round endpoint issues a plan bounded by capacity")
    bad_capacity = client.post(
        f"/api/runs/{run_id}/remeasurement-rounds", params={"capacity": 501})
    check(bad_capacity.status_code == 422, "capacity above 500 is rejected with 422")

    # A return against an unissued observation is rejected at the service edge.
    try:
        svc.submit_return(
            run_id, round_row["id"],
            ReturnInput(observation_id="jh-melt-999", remeasured_elapsed_minutes=100.0),
            USER_ID,
        )
        raise AssertionError("unissued observation should be rejected")
    except Problem as error:
        check(error.status == 422 and error.code == "order_not_issued",
              "a return for an unissued observation raises 422")
    print("all service/route checks passed")


if __name__ == "__main__":
    main()
