"""Domain-level checks for the two-strand remeasurement design and calibration."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.domain import calibration, sampling


def make_records():
    records = []
    # Six sectors, deterministic mix of focus / random-tail / below-threshold rows.
    for sector_index, sector in enumerate("ABCDEF"):
        for index in range(12):
            obs_id = f"{sector}-{index:02d}"
            tail = index >= 6  # half the rows are above threshold
            review = tail and index >= 10  # two rarest rows become focus orders
            records.append({
                "id": obs_id,
                "ramp_sector": sector,
                "exposure": "open" if index % 2 else "sheltered",
                "elapsed_minutes": 100 + index * 10 + sector_index,
                "starting_snow_cm": 5.5,
                "tail_excess_minutes": float(index) if tail else None,
                "tail_exceedance_probability": round(0.01 + index * 0.004, 4) if tail else None,
                "review": bool(review),
            })
    return records


def check(condition, message):
    if not condition:
        raise AssertionError(message)
    print(f"  ok - {message}")


def test_design_determinism_and_bounds():
    records = make_records()
    first = sampling.design(records, 20, "seed-round-1", 160.0)
    second = sampling.design(records, 20, "seed-round-1", 160.0)
    check([o["observation_id"] for o in first["orders"]]
          == [o["observation_id"] for o in second["orders"]],
          "same seed reproduces the identical plan")
    check(len(first["orders"]) <= 20, "capacity bounds issued orders")
    check(len({o["observation_id"] for o in first["orders"]}) == len(first["orders"]),
          "each observation is photographed at most once")
    check(sampling.design(records, 0, "s", 160.0)["orders"] == [],
          "capacity zero issues no orders")


def test_strands_and_redistribution():
    records = make_records()
    plan = sampling.design(records, 30, "seed-round-2", 160.0)
    strands = {o["observation_id"]: o["strand"] for o in plan["orders"]}
    focus = [o for o in plan["orders"] if o["strand"] == "focus"]
    randoms = [o for o in plan["orders"] if o["strand"] == "random"]
    check(len(focus) == 12, "all twelve focus rows are issued")
    check(len(randoms) == 18, "remaining slots are filled by random draws")
    check(all(strands[o["observation_id"]] != "focus" for o in randoms),
          "random strand never re-books a focus observation")
    per_sector = {}
    for order in plan["orders"]:
        per_sector.setdefault(order["ramp_sector"], 0)
        per_sector[order["ramp_sector"]] += 1
    check(max(per_sector.values()) - min(per_sector.values()) <= 1,
          "redistributed slots balance across sectors")
    check(all(0 <= p <= 1 for p in plan["inclusion_probabilities"].values()),
          "inclusion probabilities stay within [0,1]")
    check(plan["inclusion_probabilities"]["A-10"] == 1.0,
          "focus observation has inclusion probability one")


def test_held_sector_zero_inclusion():
    records = make_records()
    # Tiny capacity can exhaust before every sector's random frame is reached.
    plan = sampling.design(records, 12, "seed-round-3", 160.0)
    check(plan["strands"]["focus"]["issued"] == 12, "capacity consumed by focus strand")
    check(plan["strands"]["random"]["issued"] == 0, "no random slot remains")
    check(set(plan["held_sectors"]) == set("ABCDEF"),
          "sectors with no random draw are held from tail-rate publication")


def test_reconcile_retries_and_late_returns():
    records = make_records()
    plan = sampling.design(records, 30, "seed-round-4", 160.0)
    confirmations = []
    for order in plan["orders"]:
        confirmations.append({
            "observation_id": order["observation_id"],
            "remeasured_elapsed_minutes": 200.0,
        })
    # A late retry for an already returned order.
    confirmations.append({"observation_id": plan["orders"][0]["observation_id"],
                          "remeasured_elapsed_minutes": 999.0})
    # An unknown observation that was never issued.
    confirmations.append({"observation_id": "ZZ-99", "remeasured_elapsed_minutes": 200.0})
    result = calibration.calibrate(plan, confirmations)
    check(result["complete"], "round is complete once every order is back")
    check(result["accepted_returns"] == len(plan["orders"]),
          "retries do not double-count an observation")
    reasons = {item["reason"] for item in result["rejected"]}
    check("duplicate_retry_ignored" in reasons, "duplicate retry is ignored")
    check("order_not_issued" in reasons, "unknown observation is rejected")
    check(0.0 <= result["tail_rate"] <= 1.0, "pooled tail rate is a proportion")


def test_incomplete_round_and_late_acceptance():
    records = make_records()
    plan = sampling.design(records, 30, "seed-round-5", 160.0)
    partial = [{"observation_id": plan["orders"][0]["observation_id"],
                "remeasured_elapsed_minutes": 200.0}]
    result = calibration.calibrate(plan, partial)
    check(not result["complete"], "round stays open while orders are outstanding")
    check(len(result["outstanding_orders"]) == len(plan["orders"]) - 1,
          "outstanding list tracks missing orders")
    # The late record arrives against the original order and is still accepted.
    rest = [{"observation_id": o["observation_id"], "remeasured_elapsed_minutes": 120.0}
            for o in plan["orders"][1:]]
    completed = calibration.calibrate(plan, partial + rest)
    check(completed["complete"], "late records against original orders close the round")


def test_calibration_uses_inclusion_probabilities():
    records = make_records()
    plan = sampling.design(records, 40, "seed-round-6", 160.0)
    confirmations = []
    for order in plan["orders"]:
        # Focus (slowest) rows always exceed; random strand mixes outcomes so
        # the raw fraction would overstate the rate relative to the weighted one.
        value = 200.0 if order["strand"] == "focus" else 120.0
        confirmations.append({"observation_id": order["observation_id"],
                              "remeasured_elapsed_minutes": value})
    result = calibration.calibrate(plan, confirmations)
    check(result["complete"], "full round calibrates")
    check(not result["held_sectors"], "all sectors carry positive inclusion probability")
    check(result["tail_rate"] < 1.0,
          "weighted tail rate is not driven to one by focus-only slow cases")
    for sector in result["sectors"]:
        # Focus rows exceed the threshold, weighted random-frame returns do not:
        # the sector rate stays strictly inside (0, 1) rather than collapsing.
        check(0.0 < sector["tail_rate"] < 1.0,
              "weighted sector rate blends focus hits with random non-hits")
        check(sector["variance"] is not None, "random strand supplies a variance")
        check(sector["estimator"] == "hajek_ratio", "sector uses the ratio estimator")


def test_threshold_readback():
    records = make_records()
    plan = sampling.design(records, 10, "seed-round-7", 160.0)
    check(plan["threshold_minutes"] == 160.0, "release threshold is readable")
    check(all(obs in plan["inclusion_probabilities"] for obs in
              [row["id"] for row in records]),
          "every observation has a readable inclusion probability")


def test_zero_capacity_round_never_completes():
    records = make_records()
    plan = sampling.design(records, 0, "seed-round-8", 160.0)
    result = calibration.calibrate(plan, [])
    check(not result["complete"], "a round with no issued orders cannot complete")
    check(result["issued_orders"] == 0 and result["tail_rate"] is None,
          "empty round exposes no tail rate")
    # Every non-focus unit has inclusion probability zero, so sectors are held.
    check(set(result["held_sectors"]) == set("ABCDEF"),
          "zero-capacity round holds every sector from publication")


if __name__ == "__main__":
    for test in (
        test_design_determinism_and_bounds,
        test_strands_and_redistribution,
        test_held_sector_zero_inclusion,
        test_reconcile_retries_and_late_returns,
        test_incomplete_round_and_late_acceptance,
        test_calibration_uses_inclusion_probabilities,
        test_threshold_readback,
        test_zero_capacity_round_never_completes,
    ):
        print(test.__name__)
        test()
    print("all domain checks passed")
