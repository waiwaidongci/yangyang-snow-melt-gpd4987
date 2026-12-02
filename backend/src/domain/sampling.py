"""Two-strand remeasurement sampling design.

The design estimates, per ramp sector, the proportion of observations whose
remeasured melt duration stays above the fitted peaks-over-threshold model
threshold.  Two strands are confirmed concurrently:

* the *focus* strand (重点单) issues every model-flagged rare-tail observation;
* the *random* strand (随机单) draws a without-replacement probability sample
  inside every sector so the tail rate can be calibrated instead of inheriting
  the upward bias of only remeasuring the slowest cases.

A unit drawn by both strands is photographed once.  The slot it would have
consumed on the random strand is redistributed to sectors that still lack
random samples.  Inclusion probabilities follow the whole design: focus units
enter with probability one, random-only units with their sector sampling
fraction, and unsampled units with probability zero.  Sectors whose random
frame offers no draw have no positive inclusion path for their non-focus
units and are reported as held (尾率暂缓发布).
"""
import hashlib

import numpy as np

from src.domain.numeric import number


RANDOM_STRAND = "random"
FOCUS_STRAND = "focus"
SEED_SALT = "jinghe-snow-melt-remeasurement-v1"


def _stream_seed(seed_text, sector):
    digest = hashlib.sha256(f"{SEED_SALT}|{seed_text}|{sector}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


def _is_tail(row):
    return row.get("tail_excess_minutes") is not None


def _window(row):
    anchor = int(round(row["elapsed_minutes"]))
    return max(0, anchor - 12), anchor + 12


def design(records, capacity, seed_text, threshold_minutes):
    """Build the deterministic two-strand remeasurement plan.

    ``records`` are the run artifact rows (threshold and tail flags already
    attached by the POT fit).  ``capacity`` bounds the number of distinct
    remeasurement windows actually handed out, 0-500.
    """
    if not isinstance(capacity, int) or not 0 <= capacity <= 500:
        raise ValueError("capacity must be an integer between 0 and 500.")

    sectors = sorted({row["ramp_sector"] for row in records})
    by_sector = {
        sector: [row for row in records if row["ramp_sector"] == sector]
        for sector in sectors
    }

    # Focus strand: every model-flagged rare-tail review row, rarest first.
    focus_rows = sorted(
        (row for row in records if row.get("review")),
        key=lambda row: (row["tail_exceedance_probability"], -row["elapsed_minutes"], row["id"]),
    )
    focus_ids = [row["id"] for row in focus_rows]
    focus_set = set(focus_ids)

    # Random frame per sector: tail rows that are not already a guaranteed
    # focus draw, so a unit never needs two photographs.
    frames = {
        sector: sorted(
            (row for row in by_sector[sector] if _is_tail(row) and row["id"] not in focus_set),
            key=lambda row: row["id"],
        )
        for sector in sectors
    }
    # One seeded SRSWOR permutation per sector; draws come off this queue, so
    # repeated reads of the same round always reproduce the identical plan.
    queues = {}
    for sector in sectors:
        frame = list(frames[sector])
        if frame:
            rng = np.random.default_rng(_stream_seed(seed_text, sector))
            rng.shuffle(frame)
        queues[sector] = frame

    selected_ids = set()
    orders = []
    random_counts = {sector: 0 for sector in sectors}
    focus_counts = {sector: 0 for sector in sectors}

    # Issue focus orders first; they are guaranteed and consume the shared
    # capacity, which keeps the two strands from double-booking a window.
    for row in focus_rows:
        if len(selected_ids) >= capacity:
            break
        orders.append(_order(row, FOCUS_STRAND, *_window(row)))
        selected_ids.add(row["id"])
        focus_counts[row["ramp_sector"]] += 1

    # Random strand: sector-balanced without-replacement draws.  Slots freed
    # by excluding focus rows and any capacity left after the focus strand go
    # to sectors still missing random samples.
    while len(selected_ids) < capacity:
        candidates = [sector for sector in sectors if queues[sector]]
        if not candidates:
            break
        sector = min(candidates, key=lambda name: (random_counts[name], name))
        chosen = queues[sector].pop(0)
        if chosen["id"] in selected_ids:  # defensive: overlap is photographed once
            continue
        orders.append(_order(chosen, RANDOM_STRAND, *_window(chosen)))
        selected_ids.add(chosen["id"])
        random_counts[sector] += 1

    sector_design = []
    held_sectors = []
    for sector in sectors:
        frame_size = len(frames[sector])
        drawn = random_counts[sector]
        if frame_size and drawn == 0:
            # No positive inclusion path exists for the sector's non-focus
            # tail units: tail rate publication must wait for a later round.
            held_sectors.append(sector)
        sector_design.append({
            "ramp_sector": sector,
            "sector_size": len(by_sector[sector]),
            "tail_frame_size": sum(1 for row in by_sector[sector] if _is_tail(row)),
            "focus_frame_size": focus_counts[sector],
            "random_frame_size": frame_size,
            "random_drawn": drawn,
            "random_inclusion_probability": number(drawn / frame_size) if frame_size else 0.0,
            "held": bool(frame_size and drawn == 0),
        })

    # Per-unit inclusion probability across the whole design.
    inclusion = {}
    for row in records:
        if row["id"] in focus_set:
            inclusion[row["id"]] = 1.0
        else:
            frame_size = len(frames[row["ramp_sector"]])
            inclusion[row["id"]] = (
                number(random_counts[row["ramp_sector"]] / frame_size) if frame_size else 0.0
            )

    return {
        "orders": orders,
        "threshold_minutes": number(threshold_minutes),
        "capacity": capacity,
        "capacity_unit": "melt_test_recheck_windows",
        "seed": seed_text,
        "strands": {
            FOCUS_STRAND: {
                "issued": focus_counts and sum(focus_counts.values()),
                "eligible": len(focus_ids),
                "deferred": len(focus_ids) - sum(focus_counts.values()),
            },
            RANDOM_STRAND: {
                "issued": sum(random_counts.values()),
                "frame_size": sum(len(frame) for frame in frames.values()),
            },
        },
        "sectors": sector_design,
        "held_sectors": held_sectors,
        "inclusion_probabilities": inclusion,
        "selected_ids": sorted(selected_ids),
    }


def _order(row, strand, observe_from, observe_through):
    return {
        "observation_id": row["id"],
        "strand": strand,
        "ramp_sector": row["ramp_sector"],
        "exposure": row["exposure"],
        "reference_snow_depth_cm": row["starting_snow_cm"],
        "observe_from_minute": observe_from,
        "observe_through_minute": observe_through,
        "tail_exceedance_probability": row["tail_exceedance_probability"],
    }
