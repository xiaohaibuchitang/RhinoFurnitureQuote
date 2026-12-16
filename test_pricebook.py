"""Real calculation / mutation tests. Synthetic prices never touch production."""
import ast
import copy
import json
import pathlib
import random
import unittest

import FurniturePriceBook as book
import FurnitureQuoteCore as core
from test_thickness import fixture, board


def library():
    value = core.normalize_library(fixture())
    value['processes']['CARVE'].update(internal_fee=3, external_fee=4, internal_labor=5,
                                     external_labor=6, confirmed=True)
    value['purchases']['HINGE'] = dict(name='test hinge', unit='件', internal=7, external=8,
                                      weight_kg=.12, confirmed=True)
    return value


def part(**values):
    row = board('A', 12)
    row.update(role='BOARD', quantity=1, part_id='A')
    row.update(values)
    return row


def line(**values):
    result = dict(code='CARVE', quantity=2, unit='件')
    result.update(values)
    return result


class PriceBookTests(unittest.TestCase):
    def test_migration_is_lossless_and_idempotent(self):
        old = fixture()
        snapshot = copy.deepcopy(old)
        new = core.normalize_library(old)
        self.assertEqual(old, snapshot)
        self.assertEqual(new['materials']['12刨花板']['internal_price_per_m2'], old['materials']['12刨花板']['internal_price_per_m2'])
        self.assertEqual(core.normalize_library(new), new)
        self.assertEqual(new['schema_version'], '2.0')

    def test_new_processes_are_missing_not_free(self):
        value = core.normalize_library(fixture())
        result = book.evaluate([part(processes=[line()])], value)
        self.assertTrue(result['incomplete'])
        self.assertIn('特殊工艺缺价', [i['kind'] for i in result['issues']])

    def test_quantity_is_multiplied_once(self):
        result = book.evaluate([part(quantity=3, processes=[line(quantity=2)])], library())
        self.assertEqual(result['extras']['process_fee_internal'], 18)
        self.assertEqual(result['extras']['process_labor_internal'], 30)
        self.assertEqual(result['extras']['process_fee_external'], 24)
        self.assertEqual(result['extras']['process_labor_external'], 36)
        self.assertFalse(result['incomplete'])

    def test_multiple_operations_add(self):
        result = book.evaluate([part(processes=[line(), line(quantity=3)])], library())
        self.assertEqual(result['extras']['process_labor_internal'], 25)

    def test_labor_hours(self):
        value = library()
        value['processes']['CARVE']['unit'] = '小时'
        result = book.evaluate([part(processes=[line(unit='小时', quantity=10/60)])], value)
        self.assertAlmostEqual(result['extras']['process_labor_internal'], 5/6)

    def test_custom_unregistered_full_rates_can_quote(self):
        route = line(code='CUSTOM', internal_fee=0, external_fee=1, internal_labor=12, external_labor=14, confirmed=True)
        result = book.evaluate([part(processes=[route])], library())
        self.assertFalse(result['incomplete'])
        self.assertTrue(result['details'][0]['unregistered'])

    def test_custom_unregistered_partial_rates_remain_missing(self):
        result = book.evaluate([part(processes=[line(code='CUSTOM', internal_labor=12)])], library())
        self.assertTrue(result['incomplete'])

    def test_piece_override_does_not_change_master(self):
        value = library()
        snapshot = copy.deepcopy(value)
        result = book.evaluate([part(processes=[line(internal_labor=19, confirmed=True)])], value)
        self.assertEqual(result['extras']['process_labor_internal'], 38)
        self.assertEqual(value, snapshot)

    def test_blank_override_uses_master(self):
        result = book.evaluate([part(processes=[line(internal_labor='')])], library())
        self.assertEqual(result['extras']['process_labor_internal'], 10)

    def test_zero_override_is_not_blank(self):
        result = book.evaluate([part(processes=[line(internal_labor=0, confirmed=True)])], library())
        self.assertEqual(result['extras']['process_labor_internal'], 0)
        self.assertFalse(result['incomplete'])

    def test_unconfirmed_zero_override_is_missing(self):
        self.assertTrue(book.evaluate([part(processes=[line(internal_labor=0)])], library())['incomplete'])

    def test_explicit_special_without_route(self):
        self.assertEqual(book.evaluate([part(special_required='True')], library())['issues'][0]['kind'], '特殊工艺未配置')

    def test_finish_keywords_are_only_review_hints(self):
        self.assertTrue(book.evaluate([part(finish='white CNC')], library())['incomplete'])
        self.assertFalse(book.evaluate([part(finish='white CNC', process_reviewed='True')], library())['incomplete'])

    def test_explicit_required_cannot_be_waived_by_review(self):
        self.assertTrue(book.evaluate([part(special_required=True, process_reviewed=True)], library())['incomplete'])

    def test_broken_route_is_actionable(self):
        for raw in ('{bad', '{}', '[1]'):
            result = book.evaluate([part(process_json=raw)], library())
            self.assertTrue(result['issues'][0]['blocking'])

    def test_invalid_work_quantities_and_nonfinite_rates(self):
        for value in (0, -1, 'bad', 'nan', float('inf')):
            result = book.evaluate([part(processes=[line(quantity=value)])], library())
            self.assertTrue(result['issues'][0]['blocking'])
        result = book.evaluate([part(processes=[line(internal_fee='nan')])], library())
        self.assertTrue(result['issues'][0]['blocking'])

    def test_inconsistent_unit_blocks(self):
        result = book.evaluate([part(processes=[line(unit='米')])], library())
        self.assertTrue(result['issues'][0]['blocking'])

    def test_regular_labor_override_replaces_default(self):
        value = library()
        result = book.evaluate([part(quantity=3, labor_internal_override=9, labor_external_override=0)], value)
        self.assertEqual(result['extras']['regular_labor_internal'], 27)
        self.assertEqual(result['extras']['regular_labor_external'], 0)
        q = core.calculate_quote([part(quantity=3)], value, 2, extras=result['extras'])
        self.assertAlmostEqual(q['cost_per_product']['labor_internal'], 27 + value['quote'].get('pack_labor_internal', 0))

    def test_regular_labor_threshold_uses_whole_product(self):
        value = library()
        value['quote'].update(labor_high_threshold=20, internal_board_labor=1.2, internal_board_labor_high=1)
        result = book.evaluate([part(quantity=21)], value)
        self.assertEqual(result['extras']['regular_labor_internal'], 21)

    def test_nonboard_has_no_default_board_labor(self):
        result = book.evaluate([part(role='HARDWARE', quantity=4)], library())
        self.assertEqual(result['extras']['regular_labor_internal'], 0)

    def test_purchase_quantity_mass_and_independent_branch(self):
        value = library()
        result = book.evaluate([part(role='HARDWARE', quantity=3, purchase_item='HINGE')], value)
        self.assertEqual(result['extras']['purchase_internal'], 21)
        self.assertAlmostEqual(result['extras']['weight_kg'], .36)
        value['purchases']['HINGE']['independent'] = True
        result = book.evaluate([part(role='HARDWARE', quantity=3, purchase_item='HINGE')], value)
        self.assertEqual(result['extras']['purchase_internal'], 0)
        self.assertEqual(result['extras']['independent_internal'], 21)

    def test_manual_mass_prevents_double_counting(self):
        result = book.evaluate([part(role='HARDWARE', quantity=3, purchase_item='HINGE', weight_kg=.2)], library())
        self.assertEqual(result['extras']['weight_kg'], 0)

    def test_missing_purchase_and_weight_are_explicit(self):
        value = library()
        self.assertTrue(book.evaluate([part(role='HARDWARE', purchase_item='UNKNOWN')], value)['incomplete'])
        value['purchases']['HINGE']['weight_kg'] = None
        self.assertIn('物料重量', [i['kind'] for i in book.evaluate([part(role='HARDWARE', purchase_item='HINGE')], value)['issues']])

    def test_board_purchase_cannot_double_charge(self):
        result = book.evaluate([part(purchase_item='HINGE')], library())
        self.assertTrue(result['issues'][0]['blocking'])
        self.assertEqual(result['extras']['purchase_internal'], 0)

    def test_full_price_share_reconciliation_all_categories(self):
        value = library()
        rows = [part(quantity=3, processes=[line()])]
        evaluation = book.evaluate(rows, value)
        extras = evaluation['extras']
        extras.update(internal=11, external=12, independent_internal=15, independent_external=17,
                      purchase_internal=8, purchase_external=9)
        for batch in (1, 2, 7):
            quote = core.calculate_quote(rows, value, batch, extras=extras)
            for side in ('internal', 'external'):
                self.assertAlmostEqual(sum(r[side] for r in quote['breakdown']), quote['cost_per_product']['taxed_' + side])
                self.assertAlmostEqual(sum(r[side + '_share'] for r in quote['breakdown']), 1)
                self.assertAlmostEqual(quote['batch_total']['taxed_' + side], quote['cost_per_product']['taxed_' + side] * batch)
                self.assertEqual(quote['cost_per_product']['process_labor_' + side], evaluation['extras']['process_labor_' + side])

    def test_entries_cover_master_and_parameter_fields(self):
        result = book.entries(library(), [part(processes=[line()])])
        self.assertTrue(any(r['category'] == '特殊工艺人工' and r['used'] == 1 for r in result))
        self.assertTrue(any(r['category'] == '常规人工' for r in result))
        self.assertTrue(any(r['path'] == ('quote', 'vat') for r in result))
        self.assertEqual(len([r['path'] for r in result]), len({r['path'] for r in result}))

    def test_batch_price_update_only_selected_fields(self):
        value = library()
        snapshot = copy.deepcopy(value)
        selected = [r for r in book.entries(value) if r['path'] in [('processes', 'CARVE', 'internal_fee'), ('processes', 'CARVE', 'external_fee')]]
        result = book.batch_update(value, selected, 'replace', 19.7, 'supplier quote')
        self.assertEqual(value, snapshot)
        self.assertEqual(result['processes']['CARVE']['internal_fee'], 19.7)
        self.assertEqual(result['processes']['CARVE']['internal_labor'], 5)
        self.assertEqual(len(result['price_reviews']), 2)

    def test_percent_and_multiply(self):
        value = library()
        selected = [r for r in book.entries(value) if r['path'] == ('processes', 'CARVE', 'internal_fee')]
        self.assertAlmostEqual(book.batch_update(value, selected, 'percent', -10)['processes']['CARVE']['internal_fee'], 2.7)
        self.assertEqual(book.batch_update(value, selected, 'multiply', 2)['processes']['CARVE']['internal_fee'], 6)

    def test_mixed_units_replacement_blocked(self):
        value = library()
        selected = [r for r in book.entries(value) if r['path'] in [('quote', 'vat'), ('processes', 'CARVE', 'internal_fee')]]
        with self.assertRaises(book.PriceBookError): book.batch_update(value, selected, 'replace', .3)

    def test_missing_cannot_be_adjusted_as_zero(self):
        value = library()
        selected = [r for r in book.entries(value) if r['path'] == ('processes', 'PAINT', 'internal_fee')]
        with self.assertRaises(book.PriceBookError): book.batch_update(value, selected, 'percent', 5)

    def test_invalid_batch_rolls_back_all(self):
        value = library()
        old = copy.deepcopy(value)
        selected = [r for r in book.entries(value) if r['path'] in [('quote', 'internal_management'), ('quote', 'internal_profit')]]
        with self.assertRaises(book.PriceBookError): book.batch_update(value, selected, 'replace', .6)
        self.assertEqual(value, old)

    def test_invalid_numeric_and_threshold_and_raw_size(self):
        value = library()
        for path, number in [(('quote', 'labor_high_threshold'), 1.5), (('materials', '12刨花板', 'raw_length_mm'), 0), (('quote', 'vat'), 1), (('quote', 'vat'), 'nan')]:
            selected = [r for r in book.entries(value) if r['path'] == path]
            with self.assertRaises(book.PriceBookError): book.batch_update(value, selected, 'replace', number)

    def test_batch_zero_confirmation_is_used_by_calculation(self):
        value = library()
        selected = [r for r in book.entries(value) if r['path'] == ('processes', 'CARVE', 'internal_fee')]
        result = book.batch_update(value, selected, 'replace', 0, zero_confirmed=True)
        self.assertFalse(book.evaluate([part(processes=[line()])], result)['incomplete'])
        self.assertFalse(next(r for r in book.entries(result) if r['path'] == selected[0]['path'])['missing'])

    def test_json_roundtrip_prices_and_routing(self):
        value = json.loads(json.dumps(library()))
        row = part(process_json=json.dumps([line()]))
        self.assertFalse(book.evaluate([row], value)['incomplete'])

    def test_purchase_usage_and_quantity_are_distinct(self):
        result = book.evaluate([part(role='STEEL', quantity=3, purchase_item='HINGE', purchase_usage=2.5)], library())
        self.assertEqual(result['extras']['purchase_internal'], 7 * 2.5 * 3)
        self.assertAlmostEqual(result['extras']['weight_kg'], .12 * 2.5 * 3)

    def test_zero_purchase_usage_does_not_silently_become_one(self):
        with self.assertRaises(book.PriceBookError):
            book.evaluate([part(role='HARDWARE', purchase_item='HINGE', purchase_usage=0)], library())

    def test_missing_update_date_and_expiry_are_visible(self):
        value = library()
        value['processes']['CARVE']['updated'] = '2020-01-01'
        result = next(r for r in book.entries(value) if r['path'] == ('processes', 'CARVE', 'internal_fee'))
        self.assertTrue(result['needs_update'])
        self.assertIn('超过', result['review_reason'])
        value['settings']['price_valid_days'] = 0
        result = next(r for r in book.entries(value) if r['path'] == ('processes', 'CARVE', 'internal_fee'))
        self.assertFalse(result['needs_update'])

    def test_future_update_date_is_not_current_quote_evidence(self):
        value = library()
        value['processes']['CARVE']['updated'] = '9999-01-01'
        self.assertIn('未来', next(r for r in book.entries(value) if r['path'] == ('processes', 'CARVE', 'internal_fee'))['review_reason'])

    def test_bad_old_price_can_be_repaired_by_replace(self):
        value = library()
        value['processes']['CARVE']['internal_fee'] = 'bad price'
        selected = [r for r in book.entries(value) if r['path'] == ('processes', 'CARVE', 'internal_fee')]
        self.assertTrue(selected[0]['missing'])
        result = book.batch_update(value, selected, 'replace', 7.3)
        self.assertEqual(result['processes']['CARVE']['internal_fee'], 7.3)

    def test_price_review_disappears_after_successful_update(self):
        value = library()
        selected = [r for r in book.entries(value) if r['path'] == ('processes', 'CARVE', 'internal_fee')]
        self.assertTrue(selected[0]['needs_update'])
        result = book.batch_update(value, selected, 'replace', 7.3)
        refreshed = next(r for r in book.entries(result) if r['path'] == selected[0]['path'])
        self.assertFalse(refreshed['needs_update'])

    def test_source_ui_has_no_modal_editor_or_geometry_mutation(self):
        tree = ast.parse(pathlib.Path(__file__).with_name('FurnitureQuotePriceUI.py').read_text(encoding='utf-8'))
        attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertFalse(attrs.intersection({'ShowModal', 'ShowSemiModal', 'Delete', 'Transform', 'UnGroup', 'Explode'}))
        self.assertTrue({'ModifyAttributes', 'BeginUndoRecord', 'EndUndoRecord'}.issubset(attrs))


if __name__ == '__main__':
    unittest.main(verbosity=2)
