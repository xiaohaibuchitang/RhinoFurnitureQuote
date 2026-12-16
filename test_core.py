#! python 3
# -*- coding: utf-8 -*-

import copy
import json
import os

import FurnitureQuoteCore as core


def assert_true(value, message):
    if not value:
        raise AssertionError(message)


def main():
    plan = core.plan_unique_names(
        [{"object_id": "1", "part_id": ""}, {"object_id": "2", "part_id": "A"}, {"object_id": "3", "part_id": "A"}],
        "sideboard-01",
    )
    assert_true(plan["needs_rebuild"], "blank/duplicate names must be rebuilt")
    assert_true([item["part_id"] for item in plan["assignments"]] == ["SIDEBOARD-01-BRD-001", "SIDEBOARD-01-BRD-002", "SIDEBOARD-01-BRD-003"], "naming sequence")

    cut = core.cut_dimensions(1000, 500, "4边")
    assert_true(cut == (999.0, 499.0), "four-edge cut dimensions")
    assert_true(abs(core.edge_length_m(1000, 500, "4边") - 3.032) < 0.00001, "four-edge meters")

    root = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(root, "FurnitureQuotePriceLibrary.json"), "r", encoding="utf-8") as handle:
        library = json.load(handle)
    library = copy.deepcopy(library)
    material = library["materials"]["18刨花板"]
    material["internal_price_per_m2"] = 76.0
    material["external_price_per_m2"] = 82.0
    material["internal_edge_per_m"] = 1.6
    material["external_edge_per_m"] = 1.9
    library["packaging"].update({
        "carton_internal_per_m2": 8.0,
        "carton_external_per_m2": 9.0,
        "carton_kg_per_m2": 0.75,
        "foam_internal_per_m3": 300.0,
        "foam_external_per_m3": 340.0,
        "foam_density_kg_m3": 24.0,
        "corner_internal_each": 0.3,
        "corner_external_each": 0.35,
    })
    rows = [
        {"part_id": "SIDEBOARD-01-BRD-001", "length_mm": 1600, "width_mm": 400, "thickness_mm": 18, "quantity": 1, "material": "18刨花板", "edge_rule": "4边", "grain": "顺长", "allow_rotate": False},
        {"part_id": "SIDEBOARD-01-BRD-002", "length_mm": 760, "width_mm": 380, "thickness_mm": 18, "quantity": 2, "material": "18刨花板", "edge_rule": "2长", "grain": "不限", "allow_rotate": True},
        {"part_id": "SIDEBOARD-01-BRD-003", "length_mm": 380, "width_mm": 620, "thickness_mm": 18, "quantity": 4, "material": "18刨花板", "edge_rule": "4边", "grain": "不限", "allow_rotate": True},
    ]
    quote = core.calculate_quote(
        rows,
        library,
        batch_size=1,
        packaging={"length_mm": 1750, "width_mm": 520, "height_mm": 900},
        extras={"internal": 40, "external": 46, "weight_kg": 1.2},
    )
    assert_true(quote["nesting"][0]["sheet_count"] >= 1, "must allocate raw sheets")
    assert_true(not quote["unplaced"], "normal board set must fit")
    assert_true(quote["cost_per_product"]["taxed_internal"] > 0, "internal quote")
    assert_true(quote["cost_per_product"]["taxed_external"] > quote["cost_per_product"]["taxed_internal"], "external price scenario")
    assert_true(quote["weight_per_product"]["gross_kg"] > quote["weight_per_product"]["board_kg"], "gross weight")

    duplicate_blocked = False
    try:
        core.calculate_quote([rows[0], dict(rows[0])], library)
    except core.QuoteError:
        duplicate_blocked = True
    assert_true(duplicate_blocked, "duplicate names must block quote")
    print(json.dumps({
        "status": "PASS",
        "raw_yield": round(quote["nesting"][0]["raw_yield"], 4),
        "taxed_internal": round(quote["cost_per_product"]["taxed_internal"], 2),
        "gross_kg": round(quote["weight_per_product"]["gross_kg"], 2),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
