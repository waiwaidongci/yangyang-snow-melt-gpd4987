"""End-to-end domain flow on the seeded synthetic fixture (numpy/scipy only)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.domain import algorithm, calibration, sampling
from src.domain.contract import Parameters
from src.domain.fixture import sample_rows


def check(condition, message):
    if not condition:
        raise AssertionError(message)
    print(f"  ok - {message}")


def main():
    rows = sample_rows()
    result = algorithm.evaluate(rows, Parameters())
    records = result["records"]
    threshold = result["diagnostics"]["threshold_minutes"]
    print("threshold_minutes =", threshold)
    print("metrics =", result["metrics"])

    # A capacity that exceeds the focus count so the random strand engages.
    focus_eligible = sum(1 for r in records if r["review"])
    capacity = focus_eligible + 24
    plan = sampling.design(records, capacity, "fixture-round", threshold)

    check(plan["threshold_minutes"] == threshold, "plan reads back release threshold")
    check(len(plan["orders"]) <= capacity, "orders respect capacity")
    check(plan["strands"]["focus"]["issued"] == focus_eligible, "every focus order is issued")
    check(plan["strands"]["random"]["issued"] == 24, "random strand fills remaining slots")
    check(len({o["observation_id"] for o in plan["orders"]}) == len(plan["orders"]),
          "no observation is photographed twice")
    check(not plan["held_sectors"], "random draw reaches every sector")
    check(all(plan["inclusion_probabilities"][r["id"]] in (1.0,) or
              plan["inclusion_probabilities"][r["id"]] >= 0.0 for r in records),
          "inclusion probabilities are readable for all observations")

    # Every sector shows a positive random inclusion probability.
    for entry in plan["sectors"]:
        check(entry["random_inclusion_probability"] > 0.0,
              f"sector {entry['ramp_sector']} has positive random inclusion probability")
        check(entry["random_drawn"] > 0, f"sector {entry['ramp_sector']} received a random draw")

    # Returns: mirror original above/below-threshold outcome deterministically.
    confirmations = []
    sector_random_seen = {}
    for order in plan["orders"]:
        # Re-measurement lands just above threshold for focus, mixed for random.
        if order["strand"] == "focus":
            value = threshold + 5.0
        else:
            # Alternate within each sector so its random draws contain both
            # outcomes, giving a nonzero within-sector sampling variance.
            seen = sector_random_seen.get(order["ramp_sector"], 0)
            sector_random_seen[order["ramp_sector"]] = seen + 1
            value = threshold + 3.0 if seen % 2 == 0 else threshold - 4.0
        confirmations.append({
            "observation_id": order["observation_id"],
            "remeasured_elapsed_minutes": round(value, 3),
        })

    calibrated = calibration.calibrate(plan, confirmations)
    check(calibrated["complete"], "round completes when every order is returned")
    check(calibrated["threshold_minutes"] == threshold, "calibration reads back threshold")
    check(0.0 < calibrated["tail_rate"] < 1.0, "pooled tail rate is a sensible proportion")
    check(calibrated["tail_rate_standard_error"] is not None
          and calibrated["tail_rate_standard_error"] > 0.0,
          "variance yields a positive standard error")
    for sector in calibrated["sectors"]:
        check(0.0 <= sector["tail_rate"] <= 1.0,
              f"sector {sector['ramp_sector']} rate is a proportion")
    print("pooled tail_rate =", calibrated["tail_rate"],
          "se =", calibrated["tail_rate_standard_error"])

    # Round-trip determinism: same plan and same calibration reproduce.
    again = calibration.calibrate(plan, confirmations)
    check(again["tail_rate"] == calibrated["tail_rate"], "calibration is deterministic")
    print("all fixture end-to-end checks passed")


if __name__ == "__main__":
    main()
