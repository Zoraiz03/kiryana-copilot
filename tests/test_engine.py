import copy
from decimal import Decimal
import pytest
from app import engine as E, store as S, language as L

PHONE='+923005550192'

def item(name,quantity,unit,**extra):
    return {'item':name,'quantity':quantity,'unit':unit,'brand':'','confidence':.95,'operation':'set','reference_last':False,**extra}
def extraction(items=(),**extra):
    return {'intent':'order','items':list(items),'payment':'unspecified','delivery':'','transcript':'test input','answer':'','whole_order_reference':False,**extra}
def build(s,items,phone=PHONE,**extra):
    o=E.new_order(s,phone);E.apply_items(s,o,extraction(items,**extra));return o

def test_full_order_memory_substitute_edit_and_packed_guard():
    s=S.initial_state()
    o=build(s,[item('chawal',2,'kg'),item('anday',1.5,'dozen'),item('doodh',None,'',reference_last=True)])
    assert o['question']['kind']=='memory'
    E.answer(s,o,'yes');assert o['question']['kind']=='substitute'
    assert '20.00 cheaper' in o['question']['options'][0]['label']
    E.answer(s,o,'MILK-02');assert o['preview_total']=='1450.00'
    E.answer(s,o,'yes');assert o['revision']==1
    assert s['catalog']['RICE-01']['stock']=='43'
    assert s['catalog']['EGG-01']['stock']=='13.5'
    E.apply_items(s,o,extraction([item('rice',5,'kg'),item('eggs',None,'',operation='remove')],intent='edit'))
    assert o['preview_total']=='1870.00'
    E.answer(s,o,'yes')
    assert o['revision']==2 and len(o['lines'])==2
    assert s['catalog']['RICE-01']['stock']=='40'
    assert s['catalog']['EGG-01']['stock']=='15'
    assert s['catalog']['MILK-02']['stock']=='23'
    o['status']='packed';before=copy.deepcopy(o)
    E.process(s,PHONE,extraction([],intent='edit',delivery='tomorrow',transcript='Change delivery'))
    assert o==before
    assert s['decisions'][-1]['kind']=='packed_edit'
    E.decide(s,s['decisions'][-1]['id'],True)
    assert o['delivery']=='tomorrow' and o['question']['kind']=='confirm'
    E.answer(s,o,'yes');assert o['revision']==3
    assert s['catalog']['RICE-01']['stock']=='40'

def test_bulk_and_fractional_local_units():
    s=S.initial_state();o=build(s,[item('sugar',25,'kg')])
    assert o['preview_total']=='3700.00'
    E.answer(s,o,'yes');assert s['catalog']['SUG-01']['stock']=='95'
    p=s['catalog']['SUG-01']
    assert E.normalize_quantity(item('sugar',2,'paao'),p)==Decimal('.5')
    assert E.normalize_quantity(item('sugar',250,'g'),p)==Decimal('.25')
    assert E.normalize_quantity(item('eggs',18,'piece'),s['catalog']['EGG-01'])==Decimal('1.5')

def test_ambiguous_eggs_require_unit():
    s=S.initial_state();o=build(s,[item('anday',2,'')])
    assert o['question']['kind']=='unit'
    E.answer(s,o,'piece');assert o['preview_total']=='60.00'

def test_new_customer_ambiguous_rice_price_requires_choice():
    s=S.initial_state();o=build(s,[item('chawal',2,'kg')],phone='+923001111111')
    assert o['question']['kind']=='match'
    E.answer(s,o,'RICE-02',learn=True)
    assert o['preview_total']=='540.00'
    assert s['corrections']['chawal']=='RICE-02'

def test_household_large_quantity_never_silently_changes():
    s=S.initial_state();o=build(s,[item('sugar',500,'kg')])
    assert o['question']['kind']=='sanity'
    assert s['catalog']['SUG-01']['stock']=='120'
    E.answer(s,o,'5');assert o['preview_total']=='775.00'

def test_credit_limit_requires_owner_approval_and_customer_confirmation():
    s=S.initial_state();o=build(s,[item('sugar',30,'kg')],payment='credit')
    assert o['question']['kind']=='owner'
    E.decide(s,s['decisions'][-1]['id'],True)
    assert o['question']['kind']=='confirm'
    assert s['customers'][PHONE]['credit_balance_pkr']=='1200.00'
    E.answer(s,o,'yes');assert s['customers'][PHONE]['credit_balance_pkr']=='5640.00'
    E.apply_items(s,o,extraction([item('sugar',5,'kg')],intent='edit'))
    E.answer(s,o,'yes');assert s['customers'][PHONE]['credit_balance_pkr']=='1975.00'
    assert s['ledger'][-1]['credit_delta']=='-3665.00'

def test_new_number_credit_and_duplicate():
    s=S.initial_state();phone='+923008888888'
    ex=extraction([item('sugar',30,'kg')],payment='credit',transcript='thirty kilograms sugar on credit')
    E.process(s,phone,ex);o=E.active_order(s,phone)
    assert o['question']['kind']=='owner'
    n=len(s['orders']);response=E.process(s,phone,ex)
    assert 'last two minutes' in response and len(s['orders'])==n
    assert s['catalog']['SUG-01']['stock']=='120'

def test_complaint_routes_without_stock_changes():
    s=S.initial_state();before=copy.deepcopy(s['catalog'])
    E.process(s,PHONE,extraction([],intent='complaint',transcript='Yesterday’s eggs were spoiled'))
    assert s['decisions'][-1]['kind']=='complaint' and s['catalog']==before

def test_live_price_change_requires_reconfirmation():
    s=S.initial_state();o=build(s,[item('sugar',2,'kg')]);s['catalog']['SUG-01']['price_pkr']='200.00'
    result=E.answer(s,o,'yes')
    assert 'changed' in result and not o['revision']
    E.answer(s,o,'yes');assert o['total']=='400.00'

def test_stock_race_cannot_oversell():
    s=S.initial_state();s['catalog']['SUG-01']['stock']='5'
    a=build(s,[item('sugar',4,'kg')]);b=build(s,[item('sugar',4,'kg')],phone='+923002222222')
    E.answer(s,a,'yes');E.answer(s,b,'yes')
    assert a['revision']==1 and b['revision']==0
    assert s['catalog']['SUG-01']['stock']=='1'
    assert b['question']['kind']=='substitute'

def test_repeated_confirm_does_not_decrement_again():
    s=S.initial_state();o=build(s,[item('sugar',2,'kg')]);E.answer(s,o,'yes');E.answer(s,o,'yes')
    assert o['revision']==1 and s['catalog']['SUG-01']['stock']=='118'

def test_cancel_edit_preserves_committed_order():
    s=S.initial_state();o=build(s,[item('sugar',2,'kg')]);E.answer(s,o,'yes')
    E.apply_items(s,o,extraction([item('sugar',3,'kg')],intent='edit',delivery='tomorrow'))
    E.answer(s,o,'cancel');assert o['total']=='310.00' and o['delivery']=='Today'
    assert s['catalog']['SUG-01']['stock']=='118'

def test_credit_approval_invalidated_by_edit():
    s=S.initial_state();o=build(s,[item('sugar',30,'kg')],payment='credit')
    E.decide(s,s['decisions'][-1]['id'],True)
    E.apply_items(s,o,extraction([item('sugar',40,'kg')],intent='edit'))
    assert o['question']['kind']=='owner'

def test_unseen_catalog_and_changed_prices():
    s=S.initial_state();s['catalog']['OIL-99']={'sku':'OIL-99','name':'Sunflower Oil','aliases':['tel','oil'],'unit':'pack','price_pkr':'781.23','stock':'8','bulk_min':None,'bulk_price_pkr':None}
    o=build(s,[item('tel',3,'pack')]);assert o['preview_total']=='2343.69'
    E.answer(s,o,'yes');assert s['catalog']['OIL-99']['stock']=='5'

def test_local_rules_extract_generic_mixed_units():
    s=S.initial_state();ex=L.offline('3 kg cheeni, dedh dozen anday',{'catalog':list(s['catalog'].values()),'question':None})
    assert len(ex['items'])==2 and ex['items'][1]['quantity']==1.5

def test_low_confidence_asks_one_question():
    s=S.initial_state();o=build(s,[item('sugar',None,'',confidence=.4),item('eggs',None,'')])
    assert o['question']['kind']=='confidence' and o['question']['index']==0

@pytest.mark.parametrize('v',['NaN','Infinity','-Infinity','abc'])
def test_invalid_numeric_values_rejected(v):
    with pytest.raises(ValueError):E.number(v)

def test_pdf_both_languages():
    from app.invoices import invoice
    s=S.initial_state();o=build(s,[item('rice',2,'kg')]);E.answer(s,o,'yes')
    for lang in ['en','ur']:
        data=invoice(o,s['customers'][PHONE],s['catalog'],lang)
        assert data.startswith(b'%PDF-') and len(data)>1000

def test_transaction_rolls_back(tmp_path,monkeypatch):
    monkeypatch.setattr(S,'DB',tmp_path/'test.sqlite3')
    with pytest.raises(ValueError):
        with S.transaction() as s:
            s['catalog']['SUG-01']['stock']='0'
            raise ValueError('fail')
    assert S.snapshot()['catalog']['SUG-01']['stock']=='120'

def test_edit_does_not_reprice_untouched_lines():
    s=S.initial_state();o=build(s,[item('rice',2,'kg'),item('sugar',1,'kg')]);E.answer(s,o,'yes')
    s['catalog']['SUG-01']['price_pkr']='250.00'
    E.apply_items(s,o,extraction([item('rice',3,'kg')],intent='edit'))
    assert next(l for l in o['preview'] if l['sku']=='SUG-01')['unit_price']=='155.00'
    E.answer(s,o,'yes');assert o['total']=='1115.00'

def test_edit_egg_number_without_unit_does_not_assume_dozens():
    s=S.initial_state();o=build(s,[item('eggs',1,'dozen')]);E.answer(s,o,'yes')
    E.apply_items(s,o,extraction([item('eggs',2,'')],intent='edit'))
    assert o['question']['kind']=='unit'
    E.answer(s,o,'2 pieces');assert o['preview_total']=='60.00'

def test_unknown_fallback_item_is_not_silently_dropped():
    s=S.initial_state();ex=L.offline('2 kg sugar and 3 breads',{'catalog':list(s['catalog'].values()),'question':None})
    assert len(ex['items'])==2
    assert 'breads' in ex['items'][1]['item']
