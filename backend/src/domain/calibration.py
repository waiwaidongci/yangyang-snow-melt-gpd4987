"""Calibrate the over-threshold tail rate from returned remeasurements.

Late records are accepted against the originally issued orders and retries
never double-count: only the first accepted confirmation per observation is
kept.  Once every issued order is back, the tail rate is calibrated with the
inclusion probabilities of the whole sampling design rather than the raw
fraction of slow cases, so supplementing only the slowest observations cannot
bias the estimate upward.

For a sector, tail indicator ``y`` is one when the remeasured duration is at
or above the model threshold.  The Horvitz-Thompson total is
``sum(y / pi)``; the ratio (Hájek) estimator divides by ``sum(1 / pi)`` so the
estimated proportion stays inside [0, 1].  The without-replacement variance
uses the Sen-Yates-Grundy style finite-population correction on the random
strand, treating the guaranteed focus strand (pi = 1) as fixed.
"""
from src.domain.numeric import number


def _indicator(row, threshold):
    return 1 if row["remeasured_elapsed_minutes"] >= threshold else 0


def reconcile(plan, confirmations):
    """Collapse confirmations onto the issued orders, retries included once.

    Returns the accepted records keyed by observation id plus per-order
    bookkeeping.  Unknown observation ids are rejected so an order cannot be
    invented after the round is published.
    """
    issued = {order["observation_id"]: order for order in plan["orders"]}
    accepted = {}
    rejected = []
    for confirmation in confirmations:
        obs_id = confirmation["observation_id"]
        if obs_id not in issued:
            rejected.append({"observation_id": obs_id, "reason": "order_not_issued"})
            continue
        if obs_id in accepted:
            # Late retry of an already recorded order: keep the original.
            rejected.append({"observation_id": obs_id, "reason": "duplicate_retry_ignored"})
            continue
        accepted[obs_id] = {**confirmation, "strand": issued[obs_id]["strand"],
                            "ramp_sector": issued[obs_id]["ramp_sector"]}
    return accepted, rejected


def calibrate(plan, confirmations):
    threshold = plan["threshold_minutes"]
    accepted, rejected = reconcile(plan, confirmations)
    issued_ids = [order["observation_id"] for order in plan["orders"]]
    outstanding = [obs_id for obs_id in issued_ids if obs_id not in accepted]
    # A round that issued no orders has nothing to return and never completes.
    complete = bool(issued_ids) and not outstanding

    inclusion = plan["inclusion_probabilities"]
    by_sector = {}
    for obs_id, row in accepted.items():
        by_sector.setdefault(row["ramp_sector"], []).append(row)

    sectors = []
    held_sectors = list(plan["held_sectors"])
    for entry in plan["sectors"]:
        sector = entry["ramp_sector"]
        rows = by_sector.get(sector, [])
        returned = len(rows)
        item = {
            "ramp_sector": sector,
            "issued": entry["random_drawn"] + entry["focus_frame_size"],
            "returned": returned,
            "held": entry["held"],
            "random_frame_size": entry["random_frame_size"],
            "random_drawn": entry["random_drawn"],
            "random_inclusion_probability": entry["random_inclusion_probability"],
        }
        if entry["held"]:
            # No positive inclusion probability for non-focus tail units:
            # the sector tail rate is not publishable this round.
            item.update({"tail_rate": None, "estimator": "withheld",
                         "reason": "zero_inclusion_probability_sector"})
            sectors.append(item)
            continue

        ht_total = 0.0
        weight_total = 0.0
        random_pi = entry["random_inclusion_probability"] or 0.0
        random_indicators = []
        over_threshold = 0
        for row in rows:
            pi = inclusion[row["observation_id"]]
            if pi <= 0:
                continue
            y = _indicator(row, threshold)
            over_threshold += y
            ht_total += y / pi
            weight_total += 1.0 / pi
            if row["strand"] == "random" and random_pi > 0:
                random_indicators.append(y)

        hajek = number(ht_total / weight_total) if weight_total > 0 else None
        variance = _random_strand_variance(random_indicators, random_pi,
                                           entry["random_frame_size"])
        item.update({
            "tail_rate": hajek,
            "horvitz_thompson_over_threshold_total": number(ht_total),
            "weight_total": number(weight_total),
            "observed_over_threshold": over_threshold,
            "estimator": "hajek_ratio",
            "variance": variance,
            "standard_error": number(variance ** 0.5) if variance is not None else None,
        })
        sectors.append(item)

    pooled = _pooled_rate(accepted, inclusion, threshold, plan)
    return {
        "complete": complete,
        "threshold_minutes": threshold,
        "issued_orders": len(issued_ids),
        "accepted_returns": len(accepted),
        "outstanding_orders": outstanding,
        "rejected": rejected,
        "held_sectors": held_sectors,
        "partial": bool(held_sectors),
        "sectors": sectors,
        "tail_rate": pooled["tail_rate"],
        "tail_rate_variance": pooled["variance"],
        "tail_rate_standard_error": pooled["standard_error"],
        "coverage_population": "published_sectors" if held_sectors else "all_sectors",
        "inclusion_probabilities": inclusion,
    }


def _random_strand_variance(indicators, pi, frame_size):
    """SRSWOR variance of the sample mean, scaled to the frame proportion.

    The focus strand has pi = 1 and contributes no sampling variance, so the
    estimand uncertainty comes only from the random strand.  With fewer than
    two random draws a finite-population variance is not identifiable here.
    """
    n = len(indicators)
    if n < 2 or pi <= 0 or frame_size <= 0:
        return None
    mean = sum(indicators) / n
    sample_var = sum((y - mean) ** 2 for y in indicators) / (n - 1)
    fpc = 1.0 - n / frame_size
    return number(fpc * sample_var / n)


def _pooled_rate(accepted, inclusion, threshold, plan):
    ht_total = 0.0
    weight_total = 0.0
    over = 0
    for obs_id, row in accepted.items():
        pi = inclusion.get(obs_id, 0.0)
        if pi <= 0:
            continue
        y = _indicator(row, threshold)
        over += y
        ht_total += y / pi
        weight_total += 1.0 / pi
    rate = number(ht_total / weight_total) if weight_total > 0 else None

    # Pool the random-strand sampling variance across sectors.  Each sector is
    # an independent SRSWOR design; weight its proportion variance by its
    # random-frame size relative to the total publishable random frame.
    total_frame = sum(
        entry["random_frame_size"] for entry in plan["sectors"] if not entry["held"]
    )
    variance_sum = 0.0
    usable = False
    sector_lookup = {entry["ramp_sector"]: entry for entry in plan["sectors"]}
    accepted_by_sector = {}
    for row in accepted.values():
        if row["strand"] == "random":
            accepted_by_sector.setdefault(row["ramp_sector"], []).append(row)
    for sector, rows in accepted_by_sector.items():
        entry = sector_lookup[sector]
        if entry["held"]:
            continue
        pi = entry["random_inclusion_probability"]
        frame_size = entry["random_frame_size"]
        indicators = [_indicator(row, threshold) for row in rows]
        sector_var = _random_strand_variance(indicators, pi, frame_size)
        if sector_var is None or total_frame == 0:
            continue
        share = frame_size / total_frame
        variance_sum += (share ** 2) * sector_var
        usable = True
    variance = number(variance_sum) if usable else None
    return {
        "tail_rate": rate,
        "variance": variance,
        "standard_error": number(variance ** 0.5) if variance is not None else None,
        "observed_over_threshold": over,
    }
