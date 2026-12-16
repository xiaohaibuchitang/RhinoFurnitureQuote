import copy,json,unittest
from pathlib import Path
import FurnitureQuoteCore as core
import FurnitureCatalog as cat
import FurnitureEdgePricing as edge

class EdgeRepairTests(unittest.TestCase):
    def setUp(self):
        self.lib=json.loads((Path(__file__).parent/'FurnitureQuotePriceLibrary.json').read_text(encoding='utf-8-sig'))
        self.lib=cat.plan(self.lib,'TEST18','boards:18密度板',edge='edges:0.6*22素色',mode='裸板直接用')
        self.lib=cat.plan(self.lib,'TEST12','boards:12刨花板',edge='edges:0.6*16素色',mode='裸板直接用')
    def row(self,name='A',**kw):
        r=dict(part_id=name,material='TEST18',quantity=1,edge_rule='4边',grain='不限',length_mm=500,width_mm=400,thickness_mm=18,dimension_basis='FINISHED');r.update(kw);return r
    def quote(self,rows,batch=1):return core.calculate_quote(rows,self.lib,batch,dict(length_mm=600,width_mm=500,height_mm=150))
    def manual(self,i,e):return edge.build(self.lib,manual=dict(internal=i,external=e),confirmed=True)
    def test_different_rates_keep_one_sheet_group(self):
        rows=[self.row('A',edge_override_json=self.manual(1,2)),self.row('B',edge_override_json=self.manual(3,5))]
        q=self.quote(rows,3);baseline=self.quote([self.row('A'),self.row('B')],3)
        self.assertEqual(len(q['nesting']),1);self.assertEqual(q['nesting'][0]['sheet_count'],baseline['nesting'][0]['sheet_count'])
        length=core.edge_length_m(500,400,'4边',self.lib['settings'].get('edge_extra_mm',8))
        self.assertAlmostEqual(q['cost_per_product']['edge_internal'],length*4)
        self.assertAlmostEqual(q['cost_per_product']['edge_external'],length*7)
    def test_different_thickness_remains_separate(self):
        q=self.quote([self.row(),self.row('B',material='TEST12',thickness_mm=12,edge_override_json=self.manual(2,3))])
        self.assertEqual(sorted(x['thickness_mm'] for x in q['nesting']),[12,18])
    def test_reference_does_not_mutate_materials(self):
        before=copy.deepcopy(self.lib);r=self.row(edge_override_json=edge.build(self.lib,'MATERIAL|TEST12'))
        self.quote([r]);self.assertEqual(self.lib,before);self.assertEqual(r['material'],'TEST18')
    def test_price_source_is_not_actual_edge_geometry(self):
        r=self.row(edge_override_json=edge.build(self.lib,'CATALOG|edges:1*22素色'))
        self.assertEqual(edge.geometry(r,self.lib['materials']['TEST18'],self.lib)['thickness_mm'],.6)
        g,*_=core._expand_board_items([r],1,self.lib)
        self.assertAlmostEqual(next(iter(g.values()))[0]['cut_length_mm'],498.8)
        r['edge_geometry_json']=dict(mode='MANUAL',thickness_mm=1,width_mm=22)
        g,*_=core._expand_board_items([r],1,self.lib)
        self.assertAlmostEqual(next(iter(g.values()))[0]['cut_length_mm'],498)
    def test_width_must_cover_actual_board(self):
        with self.assertRaises(core.QuoteError):self.quote([self.row(edge_geometry_json=dict(mode='MANUAL',thickness_mm=.6,width_mm=16))])
    def test_follow_and_fixed(self):
        rec=edge.build(self.lib,'MATERIAL|TEST12');fixed=edge.build(self.lib,'MATERIAL|TEST12',fixed=True)
        original=fixed['internal'];self.lib['materials']['TEST12']['internal_edge_per_m']=8
        self.assertEqual(edge.resolve(dict(edge_override_json=rec),{},self.lib)['internal'],8)
        self.assertEqual(edge.resolve(dict(edge_override_json=fixed),{},self.lib)['internal'],original)
        del self.lib['materials']['TEST12'];self.assertTrue(edge.resolve(dict(edge_override_json=rec),{},self.lib)['missing'])
        self.assertFalse(edge.resolve(dict(edge_override_json=fixed),{},self.lib)['missing'])
    def test_zero_requires_explicit_confirmation(self):
        with self.assertRaises(ValueError):edge.build(self.lib,manual=dict(internal=0,external=0))
        rec=self.manual(0,0);self.assertFalse(edge.resolve(dict(edge_override_json=rec),{},self.lib)['missing'])
    def test_missing_source_is_not_zero(self):
        result=edge.resolve(dict(edge_override_json=dict(mode='CATALOG',source='edges:deleted')),{},self.lib)
        self.assertEqual(len(result['missing']),2);self.assertIsNone(result['internal'])
    def test_catalog_tax_normalization(self):
        entity=self.lib['catalog']['entities']['edges:0.6*22素色'];qid=entity['selected']['internal'];q=self.lib['catalog']['quotes'][qid]
        q.update(amount=1.13,basis='gross',tax_rate=.13)
        self.assertAlmostEqual(edge.resolve(dict(edge_override_json=dict(mode='CATALOG',source=entity['id'])),{},self.lib)['internal'],1)

if __name__=='__main__':unittest.main()
