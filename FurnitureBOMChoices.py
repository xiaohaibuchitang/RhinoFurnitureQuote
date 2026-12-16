"""BOM confirmation vocabulary and pure staging; no Rhino or file writes."""
import copy
import json

CHOICES = {
    'geometry_state': [('PENDING','待核对零件对应关系'),('ONE','一个对象对应一个真实零件'),('ASSEMBLY','一个对象包含多件，需要拆分副本')],
    'dimension_basis': [('PENDING','待确认尺寸口径'),('FINISHED','成品外尺寸（按封边厚度扣减）'),('CORE','基材/开料尺寸（不再扣封边）')],
    'process_state': [('PENDING','待核对工艺'),('REGULAR','已核对：无额外特殊工艺'),('SPECIAL','需要特殊工艺（下方配置工序）')],
    'price_review': [('PENDING','价格尚未核对'),('HISTORICAL','已核对，采用历史参考价预估'),('FACTORY','已核对，采用本次工厂询价')],
    'cost_mode': [('MATERIAL','板材按材料方案计价'),('PURCHASE','非板件引用采购底表'),('MANUAL','非板件手填费用与重量')],
    'labor_mode': [('DEFAULT','沿用底表/工序包含规则'),('INCLUDED','常规人工已包含，不再叠加'),('MANUAL','单独输入每件常规人工')],
    'weight_mode': [('GEOMETRY','板件体积 × 材料密度'),('PURCHASE','引用采购单位重量'),('MANUAL','手填单件净重')],
    'unit_review': [('PENDING','采购单位及用量待核对'),('CONFIRMED','已核对采购单位、单价和用量')],
    'packing_review': [('PENDING','包装数量/实物尚未核对'),('CONFIRMED','已核对：模型实体覆盖本套全部数量')],
}
ATTRS = {'geometry_state':'FQS_GEOMETRY_STATE','dimension_basis':'FQS_DIM_BASIS',
         'price_review':'FQS_PRICE_REVIEW','unit_review':'FQS_UNIT_REVIEW','packing_review':'FQS_PACKING_REVIEW'}

def state(row,book):
    r=copy.deepcopy(row)
    for field in ATTRS:r.setdefault(field,'PENDING')
    try:routes=book.routes(r)
    except book.PriceBookError:routes=[]
    r['process_state']='SPECIAL' if routes or book._flag(r.get('special_required')) else 'REGULAR' if book._flag(r.get('process_reviewed')) else 'PENDING'
    r['cost_mode']='MATERIAL' if r.get('role','BOARD')=='BOARD' else 'PURCHASE' if r.get('purchase_item') else 'MANUAL'
    own=[r.get('labor_internal_override',''),r.get('labor_external_override','')]
    r['labor_mode']='DEFAULT' if all(v in ('',None) for v in own) else 'INCLUDED' if all(v not in ('',None) and float(v)==0 for v in own) else 'MANUAL'
    r['weight_mode']='MANUAL' if r.get('weight_override') or (r.get('role')!='BOARD' and float(r.get('weight_kg') or 0)>0) else 'GEOMETRY' if r.get('role','BOARD')=='BOARD' else 'PURCHASE' if r.get('purchase_item') else 'MANUAL'
    r['purchase_unit']=r.get('purchase_unit','')
    return r

def validate(row,library,book):
    issues=[]
    def add(kind,text,blocking=False):issues.append(dict(kind=kind,message=text,blocking=blocking))
    if row.get('geometry_state','PENDING')!='ONE':add('零件对应待核对','请在BOM确认一个对象对应一个真实零件；多件总成应在副本中处理',True)
    if row.get('role','BOARD')=='BOARD' and row.get('dimension_basis','PENDING') not in ('FINISHED','CORE'):
        add('尺寸口径待确认','请在BOM下拉选择成品外尺寸或基材/开料尺寸',True)
    if row.get('price_review','PENDING')=='PENDING':add('价格待核对','请在BOM选择采用历史参考价或本次工厂询价')
    if str(row.get('process_reviewed','')).lower() not in ('true','1','yes','是'):add('工艺待核对','请在BOM选择常规工艺已核对或配置特殊工序')
    if row.get('purchase_item'):
        item=library.get('purchases',{}).get(row['purchase_item'],{})
        if row.get('unit_review','PENDING')!='CONFIRMED':add('采购用量待核对','请在BOM核对采购单位、单价与每件用量')
        if row.get('purchase_unit') and row['purchase_unit']!=item.get('unit'):
            add('采购单位已变化','采购单位已变化，请重新选择采购件并核对用量，不能沿用旧数量',True)
    if int(float(row.get('quantity',1)))>1:
        add('包装数量不一致','BOM数量大于1，包装没有对应实体；补齐实体后将每对象数量设为1，或只使用手填运输预估')
    return issues

def stage(row,updates,library,book,core):
    """Convert only explicit selected fields to attributes, preserving other rows."""
    r=state(row,book);r.update(updates);attrs={}
    for key in ATTRS:
        if key in updates:
            if updates[key] not in dict(CHOICES[key]):raise ValueError('请选择有效的'+key)
            attrs[ATTRS[key]]=updates[key]
    mapping={'part_id':'FQS_PART_ID','role':'FQS_PART_TYPE','material':'FQS_MATERIAL','quantity':'FQS_QTY',
        'finish':'FQS_FINISH','edge_rule':'FQS_EDGE_RULE','grain':'FQS_GRAIN','allow_rotate':'FQS_ALLOW_ROTATE',
        'dimension_override':'FQS_DIM_OVERRIDE','length_mm':'FQS_LENGTH_MM','width_mm':'FQS_WIDTH_MM','thickness_mm':'FQS_THICKNESS_MM',
        'extra_internal':'FQS_EXTRA_UNTAXED_INTERNAL','extra_external':'FQS_EXTRA_UNTAXED_EXTERNAL',
        'independent_internal':'FQS_INDEPENDENT_INTERNAL','independent_external':'FQS_INDEPENDENT_EXTERNAL',
        'weight_kg':'FQS_EXTRA_WEIGHT_KG','purchase_usage':'FQS_PURCHASE_USAGE','purchase_unit':'FQS_PURCHASE_UNIT',
        'purchase_item':'FQS_PURCHASE_ITEM','cost_confirmed':'FQS_COST_CONFIRMED'}
    if r.get('role') not in ('BOARD','ROD','HARDWARE','STEEL','GLASS','OTHER'):raise ValueError('请选择有效零件分类')
    core.positive_integer(r.get('quantity',1),'BOM数量')
    for k in ('length_mm','width_mm','thickness_mm','extra_internal','extra_external','independent_internal','independent_external','weight_kg'):
        if k in updates:book.numeric(updates[k],k,.001 if k.endswith('_mm') else 0)
    if 'cost_mode' in updates:
        mode=updates['cost_mode']
        if (r['role']=='BOARD')!=(mode=='MATERIAL'):raise ValueError('板件使用材料方案；非板件选择采购底表或手填费用')
        if mode in ('MATERIAL','MANUAL'):
            r['purchase_item']='';attrs['FQS_PURCHASE_ITEM']=''
    if r['role']=='BOARD':
        if r.get('purchase_item'):raise ValueError('板件不能同时关联采购件重复计费，请将计价方式设为板材方案')
        if r.get('material') not in library.get('materials',{}):raise ValueError('请选择存在的材料规格/方案')
    elif r.get('purchase_item'):
        item=library.get('purchases',{}).get(r['purchase_item'])
        if not item:raise ValueError('采购件已不存在，请重新选择')
        book.numeric(r.get('purchase_usage') or 1,'每件采购用量',.000000001)
        if 'purchase_item' in updates:
            r['purchase_unit']=item.get('unit','件');attrs['FQS_PURCHASE_UNIT']=r['purchase_unit']
            if updates['purchase_item']!=row.get('purchase_item'):attrs['FQS_UNIT_REVIEW']=updates.get('unit_review','PENDING')
    if 'process_state' in updates:
        ps=updates['process_state']
        if ps not in dict(CHOICES['process_state']):raise ValueError('请选择有效工艺状态')
        if ps=='REGULAR' and book.routes(r):raise ValueError('已有特殊工序，不能直接标为无特殊工艺；请明确删除清单后再保存')
        attrs.update(FQS_PROCESS_REVIEWED=str(ps!='PENDING'),FQS_SPECIAL_REQUIRED=str(ps=='SPECIAL'))
    if 'process_json' in updates:
        lines=book.routes(dict(process_json=updates['process_json']))
        for line in lines:book.process_line(line,library)
        attrs['FQS_PROCESSES']=json.dumps(lines,ensure_ascii=False)
    if 'labor_mode' in updates:
        for side in ('internal','external'):
            value='' if updates['labor_mode']=='DEFAULT' else 0 if updates['labor_mode']=='INCLUDED' else book.numeric(updates.get('labor_'+side+'_override',r.get('labor_'+side+'_override')),'常规人工')
            attrs['FQS_LABOR_'+side.upper()]=str(value)
    if 'weight_mode' in updates:
        mode=updates['weight_mode']
        if mode=='GEOMETRY' and r['role']!='BOARD':raise ValueError('非板件请选采购单重或手填重量')
        if mode=='PURCHASE' and (r['role']=='BOARD' or not r.get('purchase_item')):raise ValueError('引用采购单位重量需要先选择非板件采购项')
        attrs['FQS_WEIGHT_OVERRIDE']=str(mode=='MANUAL' and r['role']=='BOARD')
        if mode=='PURCHASE':r['weight_kg']=0;attrs['FQS_EXTRA_WEIGHT_KG']='0'
    for field,key in mapping.items():
        if field in updates:attrs[key]=str(r.get(field,''))
    if any(k in updates and str(row.get(k,''))!=str(updates[k]) for k in ('material','purchase_item','role','edge_rule','process_json','cost_mode')):
        attrs['FQS_PRICE_REVIEW']=updates.get('price_review','PENDING')
    return attrs
