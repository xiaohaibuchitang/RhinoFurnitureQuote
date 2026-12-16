import copy,json,unittest
from pathlib import Path
import FurnitureBOMChoices as c
import FurnitureQuoteCore as core
import FurniturePriceBook as book
import FurnitureCatalog as cat

class BOMChoicesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib=json.loads((Path(__file__).parent/'FurnitureQuotePriceLibrary.json').read_text(encoding='utf-8-sig'))
        cls.lib=cat.plan(cls.lib,'TEST18','boards:18密度板',edge='edges:0.6*22素色',mode='裸板直接用')
    def row(self,**kw):
        r=dict(part_id='A',role='BOARD',material='TEST18',quantity=1,edge_rule='4边',grain='不限',length_mm=500,width_mm=400,thickness_mm=18,weight_kg=0,process_json='',process_reviewed='',special_required='',geometry_state='PENDING',dimension_basis='PENDING',price_review='PENDING',purchase_item='')
        r.update(kw);return r
    def stage(self,r,**updates):return c.stage(r,updates,self.lib,book,core)
    def test_no_implicit_confirmation(self):
        result=book.evaluate([self.row()],self.lib)
        self.assertTrue(result['incomplete']);self.assertTrue(any(x['blocking'] for x in result['issues']))
        self.assertIn('工艺待核对',[i['kind'] for i in result['issues']])
    def test_batch_only_selected_fields(self):
        a=self.stage(self.row(),grain='顺长');b=self.stage(self.row(material='18密度板',quantity=3),grain='顺长')
        self.assertEqual(a,{'FQS_GRAIN':'顺长'});self.assertEqual(a,b)
    def test_edge_thickness_and_basis(self):
        self.assertEqual(core.cut_dimensions(500,400,'4边',.6,'FINISHED'),(498.8,398.8))
        self.assertEqual(core.cut_dimensions(500,400,'4边',1,'FINISHED'),(498,398))
        self.assertEqual(core.cut_dimensions(500,400,'4边',1,'CORE'),(500,400))
    def test_full_confirmation_enables_quote(self):
        r=self.row(geometry_state='ONE',dimension_basis='FINISHED',price_review='HISTORICAL',process_reviewed='True')
        self.assertFalse(book.evaluate([r],self.lib)['incomplete'])
        q=core.calculate_quote([r],self.lib,1,dict(length_mm=600,width_mm=500,height_mm=150),book.evaluate([r],self.lib)['extras'])
        self.assertGreater(q['cost_per_product']['taxed_internal'],0)
        self.assertAlmostEqual(sum(x['internal_share'] for x in q['breakdown']),1)
    def test_regular_cannot_erase_special_routes(self):
        route=dict(code='CUSTOM',unit='件',quantity=1,internal_fee=5,external_fee=6,internal_labor=2,external_labor=3,confirmed=True)
        with self.assertRaises(ValueError):self.stage(self.row(process_json=json.dumps([route])),process_state='REGULAR')
    def test_separate_labor_replaces_default(self):
        attrs=self.stage(self.row(),labor_mode='MANUAL',labor_internal_override=2.5,labor_external_override=3)
        self.assertEqual(attrs['FQS_LABOR_INTERNAL'],'2.5');self.assertEqual(attrs['FQS_LABOR_EXTERNAL'],'3.0')
    def test_new_purchase_unit_is_stored(self):
        e=next(e for e in self.lib['catalog']['entities'].values() if e['kind']=='purchases' and not e.get('review_required'))
        attrs=self.stage(self.row(role='HARDWARE'),cost_mode='PURCHASE',purchase_item=e['code'],purchase_usage=2)
        self.assertEqual(attrs['FQS_PURCHASE_UNIT'],e['unit']);self.assertEqual(attrs['FQS_UNIT_REVIEW'],'PENDING')
    def test_board_cannot_link_purchase(self):
        e=next(e for e in self.lib['catalog']['entities'].values() if e['kind']=='purchases')
        with self.assertRaises(ValueError):self.stage(self.row(),purchase_item=e['code'])
    def test_unit_review_no_longer_cleared_by_plain_save(self):
        e=next(e for e in self.lib['catalog']['entities'].values() if e['kind']=='purchases' and e.get('review_required'))
        changed=cat.edit_spec(self.lib,e['id'],{'unit':e['unit']})
        self.assertTrue(changed['catalog']['entities'][e['id']]['review_required'])
    def test_incompatible_edge_is_reported(self):
        lib=cat.plan(self.lib,'BAD18','boards:18密度板',edge='edges:0.6*15素色',mode='裸板直接用')
        self.assertIn('封边条宽度',lib['materials']['BAD18']['plan_error'])
    def test_unknown_mode_rejected(self):
        with self.assertRaises(ValueError):self.stage(self.row(),geometry_state='SOMETHING')
    def test_broken_routes_can_be_displayed_for_repair(self):
        self.assertEqual(c.state(self.row(process_json='not-json'),book)['process_state'],'PENDING')

if __name__=='__main__':unittest.main(verbosity=2)
