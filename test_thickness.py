#! python 3
# -*- coding: utf-8 -*-
"""Thickness/price regressions. All prices here are synthetic test fixtures."""
import copy
import json
import math
import unittest

import FurnitureQuoteCore as core


def fixture():
    materials = {}
    for thickness, price, density in ((12, 30, 600), (15, 70, 700)):
        materials["%d刨花板" % thickness] = {
            "raw_length_mm": 1000, "raw_width_mm": 1000,
            "density_kg_m3": density,
            "internal_price_per_m2": price, "external_price_per_m2": price + 10,
            "internal_edge_per_m": thickness / 10.0,
            "external_edge_per_m": thickness / 10.0 + 0.5,
        }
    return {"schema_version": "1.0", "materials": materials,
            "settings": {"edge_margin_mm": 0, "saw_kerf_mm": 0, "edge_extra_mm": 8},
            "quote": {"vat": 0}, "packaging": {}}


def board(part_id, thickness, **updates):
    row = {"part_id": part_id, "length_mm": 1000, "width_mm": 500,
           "thickness_mm": thickness, "quantity": 1, "material": "12刨花板",
           "finish": "白色", "grain": "不限", "edge_rule": "无", "allow_rotate": True}
    row.update(updates)
    return row


class ThicknessTests(unittest.TestCase):
    def test_separate_sheets_and_prices(self):
        result = core.calculate_quote([board("A", 12), board("B", 15)], fixture())
        self.assertEqual(len(result["nesting"]), 2)
        self.assertEqual([g["thickness_mm"] for g in result["nesting"]], [12, 15])
        self.assertEqual([g["sheet_count"] for g in result["nesting"]], [1, 1])
        self.assertEqual([g["raw_yield"] for g in result["nesting"]], [0.5, 0.5])
        self.assertEqual([g["internal_price_per_m2"] for g in result["nesting"]], [30, 70])
        self.assertEqual(result["cost_per_product"]["board_material_internal"], 100)
        self.assertEqual(result["cost_per_product"]["board_material_external"], 120)
        self.assertAlmostEqual(result["weight_per_product"]["board_kg"], 8.85)
        self.assertEqual(result["material_resolution"][1]["material"], "15刨花板")

    def test_batch_two_separate_full_sheets(self):
        result = core.calculate_quote([board("A", 12), board("B", 15)], fixture(), batch_size=2)
        self.assertEqual([g["sheet_count"] for g in result["nesting"]], [1, 1])
        self.assertEqual([g["raw_yield"] for g in result["nesting"]], [1, 1])
        self.assertEqual([g["material_internal_per_product"] for g in result["nesting"]], [15, 35])
        self.assertEqual(result["cost_per_product"]["board_material_internal"], 50)

    def test_edge_cost_uses_resolved_thickness(self):
        result = core.calculate_quote([board("A", 12, edge_rule="4边"),
                                       board("B", 15, edge_rule="4边")], fixture(), batch_size=3)
        expected = 3.032 * (1.2 + 1.5)
        self.assertAlmostEqual(result["cost_per_product"]["edge_internal"], expected)
        self.assertAlmostEqual(sum(g["edge_internal_per_product"] for g in result["nesting"]), expected)

    def test_missing_thickness_blocks(self):
        with self.assertRaisesRegex(core.QuoteError, "缺少同材质对应厚度"):
            core.calculate_quote([board("MISSING", 18)], fixture())

    def test_no_cross_family_guessing(self):
        library = fixture()
        library["materials"]["2.5密度板"] = dict(library["materials"]["12刨花板"])
        with self.assertRaisesRegex(core.QuoteError, "缺少同材质对应厚度"):
            core.calculate_quote([board("WRONG-FAMILY", 2.5)], library)

    def test_legacy_migration_preserves_prices_and_input(self):
        library = fixture()
        before = copy.deepcopy(library)
        normalized = core.normalize_library(library)
        self.assertEqual(library, before)
        self.assertEqual(normalized["materials"]["12刨花板"]["thickness_mm"], 12)
        self.assertEqual(normalized["materials"]["12刨花板"]["family"], "刨花板")
        self.assertEqual(normalized["materials"]["12刨花板"]["internal_price_per_m2"], 30)

    def test_nominal_tolerance(self):
        result = core.calculate_quote([board("A", 11.9), board("B", 12.1)], fixture())
        self.assertEqual(len(result["nesting"]), 1)
        self.assertEqual(result["nesting"][0]["thickness_mm"], 12)
        self.assertEqual(result["nesting"][0]["measured_thickness_range_mm"], [11.9, 12.1])
        with self.assertRaises(core.QuoteError):
            core.calculate_quote([board("C", 12.3)], fixture())

    def test_ambiguous_price_spec_blocks(self):
        library = fixture()
        library["materials"]["15刨花板备用"] = dict(library["materials"]["15刨花板"],
                                                  family="刨花板", thickness_mm=15)
        with self.assertRaisesRegex(core.QuoteError, "匹配多个价格规格"):
            core.calculate_quote([board("A", 15)], library)

    def test_explicit_spec_beats_ambiguous_candidates(self):
        library = fixture()
        library["materials"]["15刨花板备用"] = dict(library["materials"]["15刨花板"],
                                                  family="刨花板", thickness_mm=15,
                                                  internal_price_per_m2=99)
        result = core.calculate_quote([board("A", 15, material="15刨花板备用")], library)
        self.assertEqual(result["cost_per_product"]["board_material_internal"], 99)

    def test_finish_and_grain_stay_separate(self):
        result = core.calculate_quote([board("A", 12), board("B", 12, finish="木色"),
                                       board("C", 12, grain="顺长")], fixture())
        self.assertEqual(len(result["nesting"]), 3)
        self.assertEqual(result["cost_per_product"]["board_material_internal"], 90)

    def test_each_spec_uses_own_raw_size(self):
        library = fixture()
        library["materials"]["15刨花板"]["raw_width_mm"] = 500
        result = core.calculate_quote([board("A", 12), board("B", 15)], library)
        self.assertEqual([g["raw_yield"] for g in result["nesting"]], [0.5, 1])
        self.assertEqual(result["cost_per_product"]["board_material_internal"], 65)

    def test_invalid_numeric_thickness(self):
        for thickness in (0, -1, float("nan"), float("inf")):
            with self.subTest(thickness=thickness), self.assertRaises(core.QuoteError):
                core.calculate_quote([board("A", thickness)], fixture())

    def test_grain_orientation(self):
        library = fixture()
        library["materials"]["12刨花板"]["raw_width_mm"] = 600
        width_grain = core.calculate_quote([board("A", 12, grain="顺宽", length_mm=500, width_mm=900)], library)
        placement = width_grain["nesting"][0]["layouts"][0][0]
        self.assertTrue(placement["rotated"])
        self.assertEqual((placement["length_mm"], placement["width_mm"]), (900, 500))
        long_grain = core.calculate_quote([board("B", 12, grain="顺长", length_mm=500, width_mm=900)], library)
        self.assertEqual(long_grain["unplaced"], ["B#1"])

    def test_layout_all_parts_inside_and_nonoverlapping(self):
        library = fixture()
        library["settings"].update(edge_margin_mm=10, saw_kerf_mm=5)
        rows = [board("B%d" % i, 12 if i % 2 else 15, length_mm=230 + i * 13,
                      width_mm=90 + i * 7) for i in range(1, 19)]
        result = core.calculate_quote(rows, library, batch_size=3)
        self.assertFalse(result["unplaced"])
        self.assertEqual(sum(len(s) for g in result["nesting"] for s in g["layouts"]), 54)
        for group in result["nesting"]:
            self.assertAlmostEqual(group["raw_yield"], group["part_area_m2"] / group["raw_area_m2"])
            for sheet in group["layouts"]:
                for i, part in enumerate(sheet):
                    x, y, length, width = [part[k] for k in ("x_mm", "y_mm", "length_mm", "width_mm")]
                    self.assertGreaterEqual(x, 10)
                    self.assertGreaterEqual(y, 10)
                    self.assertLessEqual(x + length, group["raw_length_mm"] - 10 + core.EPS)
                    self.assertLessEqual(y + width, group["raw_width_mm"] - 10 + core.EPS)
                    for other in sheet[i + 1:]:
                        self.assertTrue(x + length + 5 <= other["x_mm"] + core.EPS or
                                        other["x_mm"] + other["length_mm"] + 5 <= x + core.EPS or
                                        y + width + 5 <= other["y_mm"] + core.EPS or
                                        other["y_mm"] + other["width_mm"] + 5 <= y + core.EPS)

    def test_price_warning_not_silent_valid_quote(self):
        library = fixture()
        library["materials"]["15刨花板"]["internal_price_per_m2"] = 0
        result = core.calculate_quote([board("A", 15)], library)
        self.assertTrue(any("真实采购价" in warning for warning in result["warnings"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
