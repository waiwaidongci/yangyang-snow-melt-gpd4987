"""In-memory stand-in for PostgreSQL used by the service/route tests."""
from contextlib import contextmanager
from types import SimpleNamespace

from src.enums import RunState, Verdict


class Store:
    def __init__(self):
        self.reset()

    def reset(self):
        self.runs = {}
        self.reviews = {}
        self.rounds = {}
        self.returns = {}
        self.audit = []

    def seed_run(self, run_id, dataset_id, rows, result, approved, actor):
        self.runs[run_id] = {
            "id": run_id, "dataset_id": dataset_id, "created_by": actor,
            "state": RunState.SUCCEEDED, "attempts": 1, "parameters": {"tail_quantile": 0.69},
            "request_key": None, "claim_token": None, "lease_until": None,
            "failure": None, "finished_at": None,
            "report": {
                "dataset_sha256": "0" * 64, "observations": len(rows),
                "metrics": result["metrics"], "diagnostics": result["diagnostics"],
                "handoff": {"review_ids": [r["id"] for r in result["records"] if r["review"]]},
                "artifact": {"columns": list(result["records"][0]), "records": result["records"]},
            },
        }
        if approved:
            self.reviews[run_id] = {
                "run_id": run_id, "verdict": Verdict.APPROVE, "note": "approved in test",
                "created_at": None, "reviewer": "reviewer",
            }

    @contextmanager
    def connection(self):
        yield Connection(self)


class Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class Connection:
    """Minimal executor dispatching the small SQL surface the models use."""

    def __init__(self, store):
        self.store = store

    def execute(self, sql, args=()):
        text = " ".join(sql.split())
        if text.startswith("INSERT INTO remeasurement_rounds"):
            return self._insert_round(args)
        if text.startswith("SELECT ") and "remeasurement_rounds" in text and "WHERE id=" in text:
            return Result([self.store.rounds.get(args[0])] if args[0] in self.store.rounds else [])
        if "FROM remeasurement_rounds WHERE run_id=%s AND capacity=%s" in text:
            match = [r for r in self.store.rounds.values()
                     if r["run_id"] == args[0] and r["capacity"] == args[1]]
            return Result(match[:1])
        if "FROM remeasurement_rounds WHERE run_id=%s" in text:
            rows = [self._summary(r) for r in self.store.rounds.values() if r["run_id"] == args[0]]
            rows.sort(key=lambda r: r["created_at"], reverse=True)
            return Result(rows[args[2]: args[2] + args[1]])
        if text.startswith("INSERT INTO remeasurement_returns"):
            return self._insert_return(args)
        if "FROM remeasurement_returns WHERE round_id=%s" in text:
            return Result(list(self.store.returns.get(args[0], {}).values()))
        if text.startswith("UPDATE remeasurement_rounds"):
            round_id = args[0]
            if round_id in self.store.rounds and self.store.rounds[round_id]["state"] == "open":
                self.store.rounds[round_id]["state"] = "complete"
            return Result([])
        if text.startswith("SELECT * FROM runs WHERE id=%s"):
            return Result([self.store.runs[args[0]]] if args[0] in self.store.runs else [])
        if text.startswith("SELECT r.run_id"):
            return Result([self.store.reviews[args[0]]] if args[0] in self.store.reviews else [])
        if text.startswith("INSERT INTO audit_events"):
            self.store.audit.append(args)
            return Result([])
        raise AssertionError(f"unhandled SQL in fake store: {text[:60]}")

    def _summary(self, round_row):
        return {key: round_row[key] for key in
                ("id", "run_id", "capacity", "state", "created_by", "created_at", "completed_at")}

    def _insert_round(self, args):
        round_id, run_id, capacity, plan, actor = args
        for row in self.store.rounds.values():
            if row["run_id"] == run_id and row["capacity"] == capacity:
                return Result([])  # ON CONFLICT DO NOTHING
        import datetime
        row = {
            "id": round_id, "run_id": run_id, "capacity": capacity, "state": "open",
            "plan": plan.value, "created_by": actor,
            "created_at": datetime.datetime.utcnow(), "completed_at": None,
        }
        self.store.rounds[round_id] = row
        return Result([{"id": round_id}])

    def _insert_return(self, args):
        round_id, obs_id, minutes, note, actor = args
        bucket = self.store.returns.setdefault(round_id, {})
        if obs_id in bucket:
            return Result([])  # ON CONFLICT DO NOTHING
        import datetime
        bucket[obs_id] = {
            "observation_id": obs_id, "remeasured_elapsed_minutes": minutes,
            "note": note, "submitted_by": actor,
            "created_at": datetime.datetime.utcnow(),
        }
        return Result([{"observation_id": obs_id}])


store = Store()


def reset():
    store.reset()


def seed_run(run_id, dataset_id, rows, result, approved, actor):
    store.seed_run(run_id, dataset_id, rows, result, approved, actor)
