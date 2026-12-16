import sys,json,math
from pathlib import Path
d=Path(__file__).resolve().parent
sys.path.insert(0,str(d))
import Cabinet090 as A, FurnitureQuoteCore as core, FurniturePriceBook as B, QuotePolicy080 as P
lib=json.loads((d/'FurnitureQuotePriceLibrary.json').read_text(encoding='utf8'))
ref=json.loads((d/'PricingRules090.json').read_text(encoding='utf8'))['hardware']
checks={}
def ok(k,v):
 checks[k]=bool(v)
 assert v,k
for code,v in ref.items():
 item=lib['purchases'][code]
 assert item['unit']=='件' and item['internal']==item['external']==v['net']
ok('90种原表五金均为Pcs且单价相同',len(ref)==90)
ok('名称规则',all(A.identify(s)==k for s,k in [('door','平开门'),('无拉手门','无拉手门'),('移门','移门'),('抽侧板','抽侧板'),('抽屉面板','抽面'),('层板托','层板托'),('合页','铰链'),('玻璃','玻璃')]))
def item(k,qty=1,depth=400):return dict(kind=k,qty=qty,depth=depth,width_axis=0)
def hw(seq,cfg={}):return A.hardware(seq,ref,cfg,lib)
def counts(seq,cfg={}):return [r['qty'] for r in hw(seq,cfg)][:4]
ok('四门三抽两层',[8,6,7,8]==counts([item('平开门',4),item('抽面',3),item('活动层板',2)]))
ok('无拉手移门固定层',[2,2,0,0]==counts([item(k) for k in ('无拉手门','无拉手抽面','移门','固定层板','抽侧板','抽底')]))
ok('柜体比例规则可调',[6,2,4,0]==counts([item('平开门',2),item('抽面',2)],dict(hinges=3,slides=1)))
ok('已画件超出不负数',[0,0,0,0]==counts([item('平开门'),item('拉手',4),item('铰链',3)]))
ok('不足305mm不猜规格',hw([item('抽面',depth=250)])[1]['problems'])
ok('深度选择轨道',all(hw([item('抽面',depth=depth)])[1]['source'].endswith(str(row)) for depth,row in [(330,472),(400,480),(460,485)]))
ok('手动取消另补',counts([item('平开门')],{'options':{'拉手':{'qty':0}}})==[2,0,0,0])
ok('不跨厚度',not A.material(dict(kind='顶板',label='18板',thickness=16),lib))
ok('圆棒不是板材',not A.material(item('圆棒'),lib))
ok('多门配件成本与用量',math.isclose(B.evaluate(A.virtual(hw([item('平开门',4)]),'HISTORICAL'),lib)['extras']['purchase_internal'],8*1.57+4*1.6))
ok('原表价格不充当工厂询价',any(i['kind']=='工厂价未落实' for i in B.evaluate(A.virtual(hw([item('平开门')]),'FACTORY'),lib)['issues']))
ok('所有板种按原表计件',sum(P.counted(lib,k) for k,v in lib['materials'].items() if not v.get('catalog_plan'))==14)
ok('背板不计件',not P.counted(lib,'参考·背板 2.5mm 密度板 单贴PU'))
ok('原表人工换档',all(P.labor(lib['quote'],cnt)['internal']==val for cnt,val in [(20,1.2),(21,1.)]))
ok('小件包装仅1和2件',all(math.isclose(P.labor(lib['quote'],cnt)['pack_internal'],2/1.13 if cnt in (1,2) else 0) for cnt in range(5)))
ok('天地盖双盒',math.isclose(P.carton(dict(carton_mode080='天地盖',template090=True),900,500,200),((1300*1400-900*500)+(1280*1370-890*490))/1e6))
row=dict(part_id='T01',quantity=3,length_mm=800,width_mm=300,thickness_mm=18,material='参考·柜体 18mm 刨花板 双贴素色',edge_rule='4边',dimension_basis='FINISHED')
lib['settings']['template_cut090']=True
res=core.calculate_quote([row],lib,2,dict(length_mm=900,width_mm=500,height_mm=200))
ok('多件同一BOM行仅加一组8mm',math.isclose(res['nesting'][0]['edge_m_per_product'],6.632))
ok('每边原表扣减0.5mm',math.isclose(res['nesting'][0]['part_area_m2'],799*299*6/1e6))
import BoardKit100 as K
def board(k,label=''):
 return dict(kind=k,qty=1,depth=400,width_axis=0,depth_axis=1,size=[500,335,18],thickness=18,label=label)
def run(seq,cfg={}):return {x['key']:x for x in K.build(seq,hw(seq,cfg),cfg,lib)}
testset=[board('平开门'),board('抽面'),board('背板'),board('抽侧板')]
a=run(testset)
ok('抽盒缺件',a['box']['missing'])
ok('移门提醒',run([board('移门')])['sliding']['missing'])
ok('薄抽底匹配',A.material(dict(kind='抽底',thickness=2.5,label=''),lib).startswith('参考·背板'))
ok('缺价必提示',a['tape']['missing'] and a['label']['missing'])
ok('抽侧优先于柜深',hw(testset)[1]['source'].endswith('472'))
ok('工厂询价不冒用历史',run(testset,{'review':'FACTORY'})['hinge']['missing'])
ok('板件每抽8钉',a['drawer']['qty']==8)
ok('手动改件级联',run(testset,{'options':{'铰链':{'qty':3}}})['hinge']['qty']==12)
ok('取消背板扣后螺钉归零',run(testset,{'kit100':{'clip':{'state':3}}})['clipbolt']['qty']==0)
ok('背板枪钉不重复',run([board('背板','打枪钉')])['clip']['qty']==0)
ok('已配斜切不重复',not run([dict(board('平开门','斜切'),routes=['TPL-209'])])['P209']['qty'])
ok('特殊工艺识别未取价',run([board('平开门','开槽')])['special']['missing'])
ok('层板托变更',counts([board('固定层板')])[-1]==0)
ok('薄板穿线孔',run([dict(board('背板'),big_holes=2,thickness=3)])['P208']['qty']==2)
ok('按数量改价与手填单重',run(testset,{'kit100':{'hinge':{'state':1,'qty':9,'rates':[1,2],'mass':.002}}})['hinge']['amounts']==[9,18])
ok('旧价原表K292',a['hinge']['source'][0]=='S18!K292' and a['hinge']['prices']==[.02,.02])
one=next(k for k in lib['purchases'] if k.endswith('@R292'))
ok('已有同规格钉只扣一次',run(testset+[dict(board('其他五金'),buy=one,qty=2)])['hinge']['qty']==6)
ok('备选规格可取价',all(all(n and n>0 for n in K.rate_info(lib,eid)[1]) for x in a.values() for eid in x['options']))
print(len(checks),'PASS')
