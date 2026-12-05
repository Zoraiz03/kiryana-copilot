"""Deterministic shop rules. Every public mutation runs inside a SQLite transaction."""
import copy
import hashlib
import json
import re
import uuid
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import datetime
from difflib import SequenceMatcher
from .store import now

D=Decimal

def number(value):
    try:
        result=D(str(value))
        if not result.is_finite(): raise ValueError('Quantity must be finite.')
        return result
    except (InvalidOperation,TypeError):raise ValueError('Enter a valid quantity.')

def money(value):return str(number(value).quantize(D('.01'),rounding=ROUND_HALF_UP))
def qty(value):return format(number(value).normalize(),'f')
def uid():return uuid.uuid4().hex[:12]
def normalize_phone(value):
    digits=re.sub(r'\D','',str(value))
    if digits.startswith('03'):digits='92'+digits[1:]
    if not 8<=len(digits)<=15:raise ValueError('Enter a valid customer phone number.')
    return '+'+digits

def message(s,phone,role,text,**extra):
    m={'id':uid(),'phone':phone,'role':role,'text':text,'time':now(),**extra}
    s['messages'].append(m)
    return m

def customer(s,phone):
    if phone not in s['customers']:
        s['customers'][phone]={'phone':phone,'name':'New customer','type':'household','credit_limit_pkr':'0.00','credit_balance_pkr':'0.00','last_order':{'items':[]},'new':True}
    return s['customers'][phone]

def active_order(s,phone):
    return next((o for o in reversed(list(s['orders'].values())) if o['phone']==phone and o['status'] not in ['delivered','cancelled']),None)

def flag(s,o,kind,reason,payload=None):
    existing=next((d for d in s['decisions'] if d['order_id']==o['id'] and d['kind']==kind and d['status']=='pending'),None)
    if existing:return existing
    d={'id':uid(),'order_id':o['id'],'phone':o['phone'],'kind':kind,'reason':reason,'payload':payload,'status':'pending','time':now()}
    s['decisions'].append(d)
    return d

def new_order(s,phone):
    s['sequence']+=1
    o={'id':f'KC-{s["sequence"]:04d}','phone':phone,'status':'new','lines':[], 'draft':[], 'payment':'cash','delivery':'Today',
       'total':'0.00','revision':0,'versions':[],'question':None,'created_at':now(),'updated_at':now(),'credit_approval':None}
    s['orders'][o['id']]=o
    return o

def matches(s,raw,c):
    term=raw['item'].lower().strip()
    learned=s['corrections'].get(term)
    if learned and learned in s['catalog']:return [s['catalog'][learned]]
    scored=[]
    for p in s['catalog'].values():
        names=[p['sku'],p['name'],*p['aliases']]
        score=max((1 if term==a.lower() else .9 if term and term in a.lower() else SequenceMatcher(None,term,a.lower()).ratio()) for a in names)
        if raw.get('brand') and raw['brand'].lower() in p['name'].lower():score+=1
        if raw.get('sku_hint')==p['sku']:score=max(score,.85)
        if score>=.58:scored.append((score,p))
    scored.sort(key=lambda x:x[0],reverse=True)
    if not scored:return []
    top=scored[0][0]
    result=[p for score,p in scored if score>=top-.12]
    history=[l['sku'] for l in c.get('last_order',{}).get('items',[])]
    result.sort(key=lambda p:p['sku'] not in history)
    return result

def normalize_quantity(raw,p):
    q=number(raw['quantity'])
    if q<=0 or q>D('1000000'):raise ValueError('Quantity must be greater than zero and at most 1,000,000.')
    u=raw.get('unit','').lower().strip()
    maps={'kgs':'kg','kilo':'kg','kilogram':'kg','kilograms':'kg','کلو':'kg','grams':'g','gram':'g','pao':'paao','پاؤ':'paao',
          'darjan':'dozen','dozens':'dozen','درجن':'dozen','packs':'pack','packet':'pack','packets':'pack','pcs':'piece','pieces':'piece','eggs':'piece','egg':'piece','litre':'liter','litres':'liter','liters':'liter'}
    u=maps.get(u,u)
    target=p['unit']
    if not u:return None
    if target=='kg' and u in ['g','paao']:q*=D('.001') if u=='g' else D('.25')
    elif target=='dozen' and u=='piece':q/=12
    elif target=='pack' and u=='liter' and '1l' in p['name'].lower():pass
    elif u!=target:raise ValueError(f'Use {target} for {p["name"]}.')
    if target=='dozen' and q*12 != (q*12).to_integral_value():raise ValueError('Egg quantities must be whole eggs.')
    if target=='pack' and q!=q.to_integral_value():raise ValueError('Packs must be whole numbers.')
    return q

def rate(p,q):
    if p.get('bulk_min') and q>=number(p['bulk_min']):return number(p['bulk_price_pkr'])
    return number(p['price_pkr'])

def ask(o,kind,text,index=None,options=None,**extra):
    o['question']={'kind':kind,'text':text,'index':index,'options':options or [],**extra}
    o['status']='needs clarification'
    return text

def quote(s,o):
    """Stops at the first unresolved money-affecting question."""
    c=customer(s,o['phone']);o['question']=None
    calculated=[]
    for i,raw in enumerate(o['draft']):
        if number(raw.get('confidence',1))<D('.7') and not raw.get('reviewed'):
            return ask(o,'confidence',f'I read “{raw["item"]}”. Is that correct?',i,[{'label':'Yes, correct','value':'yes'},{'label':'Remove item','value':'remove'}])
        if not raw.get('sku'):
            candidates=matches(s,raw,c)
            if not candidates:return ask(o,'match',f'Which catalog item did you mean by “{raw["item"]}”?',i,[{'label':p['name'],'value':p['sku']} for p in s['catalog'].values()])
            history=[l['sku'] for l in c.get('last_order',{}).get('items',[])]
            if len(candidates)>1 and candidates[0]['sku'] not in history and len({p['price_pkr'] for p in candidates})>1:
                return ask(o,'match',f'Which {raw["item"]} would you like?',i,[{'label':f'{p["name"]} · Rs {p["price_pkr"]}/{p["unit"]}','value':p['sku']} for p in candidates])
            raw['sku']=candidates[0]['sku']
        p=s['catalog'][raw['sku']]
        if raw.get('reference_last') and not raw.get('memory_ok'):
            last=next((l for l in c.get('last_order',{}).get('items',[]) if l['sku']==p['sku']),None)
            if last:
                if raw.get('quantity') is None:raw['quantity']=last['quantity']
                if not raw.get('unit'):raw['unit']=last['unit']
                return ask(o,'memory',f'Last time: {raw["quantity"]} {raw["unit"]} {p["name"]}. Same?',i,[{'label':'Yes, same','value':'yes'},{'label':'Remove item','value':'remove'}])
            return ask(o,'quantity',f'I have no previous quantity for {p["name"]}. How many {p["unit"]}?',i)
        if raw.get('quantity') is None:
            return ask(o,'quantity',f'How many {p["unit"]} of {p["name"]} would you like?',i)
        try:q=normalize_quantity(raw,p)
        except ValueError as e:return ask(o,'quantity',str(e)+' What quantity should I use?',i)
        if q is None:
            units=['piece','dozen'] if p['unit']=='dozen' else [p['unit']]
            return ask(o,'unit',f'What unit did you mean for {raw["quantity"]} {p["name"]}?',i,[{'label':u,'value':u} for u in units])
        threshold=D('50') if c['type']=='household' and p['unit']=='kg' else D('10') if c['type']=='household' and p['unit']=='dozen' else D('100') if c['type']=='household' else D('10000')
        if q>threshold and not raw.get('sanity_ok'):
            return ask(o,'sanity',f'That is {qty(q)} {p["unit"]} of {p["name"]}. Is that quantity correct?',i,[{'label':'Yes, correct quantity','value':'yes'}])
        reserved=sum(number(l['quantity']) for l in o['lines'] if l['sku']==p['sku'])
        already=sum(number(l['quantity']) for l in calculated if l['sku']==p['sku'])
        available=number(p['stock'])+reserved-already
        if q>available:
            alternatives=[a for a in s['catalog'].values() if a['sku']!=p['sku'] and a['unit']==p['unit'] and set(a['aliases']) & set(p['aliases']) and number(a['stock'])>=q]
            options=[]
            for a in alternatives:
                diff=(rate(a,q)-rate(p,q))*q
                options.append({'label':f'{a["name"]} · Rs {money(abs(diff))} {"cheaper" if diff<0 else "more" if diff>0 else "difference"} for {qty(q)} {p["unit"]}','value':a['sku']})
            options.append({'label':'Remove item','value':'remove'})
            return ask(o,'substitute',f'{p["name"]}: only {qty(max(available,D(0)))} {p["unit"]} available. Which option would you like?',i,options)
        line_rate=number(raw['locked_price']) if raw.get('locked_price') is not None else rate(p,q)
        calculated.append({'sku':p['sku'],'name':p['name'],'quantity':qty(q),'unit':p['unit'],'unit_price':money(line_rate),
                           'subtotal':money(line_rate*q),'bulk':line_rate!=number(p['price_pkr']),'locked':raw.get('locked_price') is not None})
    # Aggregate duplicate lines before applying bulk thresholds.
    grouped={}
    for line in calculated:
        if line['sku'] in grouped:grouped[line['sku']]['quantity']=qty(number(grouped[line['sku']]['quantity'])+number(line['quantity']))
        else:grouped[line['sku']]=line
    for line in grouped.values():
        p=s['catalog'][line['sku']];r=number(line['unit_price']) if line.pop('locked',False) else rate(p,number(line['quantity']))
        line.update(unit_price=money(r),subtotal=money(r*number(line['quantity'])),bulk=r!=number(p['price_pkr']))
    o['preview']=list(grouped.values());o['preview_total']=money(sum(number(l['subtotal']) for l in o['preview']))
    if not calculated:return ask(o,'empty','Your draft is empty. What would you like to order?')
    total=number(o['preview_total'])
    fingerprint=hashlib.sha256(json.dumps([o['preview'],o['payment'],o['delivery']],sort_keys=True).encode()).hexdigest()
    if o['payment']=='credit':
        old=number(o['total']) if o['revision'] and o.get('committed_payment')=='credit' else D(0)
        exposure=number(c['credit_balance_pkr'])-old+total
        if (exposure>number(c['credit_limit_pkr']) or (c.get('new') and total>=5000)) and o.get('credit_approval')!=fingerprint:
            flag(s,o,'credit',f'Credit approval: Rs {money(total)} order; projected balance Rs {money(exposure)} / limit Rs {c["credit_limit_pkr"]}.',{'fingerprint':fingerprint})
            o['status']='needs clarification'
            return ask(o,'owner','This credit request needs the shopkeeper’s approval. You can also choose cash.',options=[{'label':'Pay cash','value':'cash'}])
    o['fingerprint']=fingerprint
    return ask(o,'confirm',f'{len(o["preview"])} items · Total Rs {o["preview_total"]} · {o["payment"]}. Confirm this {"updated " if o["revision"] else ""}order?',options=[{'label':'Confirm order','value':'yes'},{'label':'Cancel draft','value':'cancel'}])

def commit(s,o):
    # Re-evaluate against live prices and stock while holding the write transaction.
    prior=o.get('fingerprint')
    text=quote(s,o)
    if o['question']['kind']!='confirm':return text
    if prior and prior!=o['fingerprint']:
        return 'The price or order changed. '+text
    before={l['sku']:number(l['quantity']) for l in o['lines']}
    after={l['sku']:number(l['quantity']) for l in o['preview']}
    for sku in before.keys()|after.keys():
        p=s['catalog'][sku]
        newstock=number(p['stock'])+before.get(sku,D(0))-after.get(sku,D(0))
        if newstock<0:raise ValueError('Stock changed. Please review the order again.')
        p['stock']=qty(newstock)
    old_total=number(o['total']);old_lines=copy.deepcopy(o['lines'])
    o['lines']=copy.deepcopy(o['preview']);o['total']=o['preview_total'];o['revision']+=1
    o['status']='new';o['question']=None;o['updated_at']=now()
    changed=[]
    old_map={l['sku']:l for l in old_lines};new_map={l['sku']:l for l in o['lines']}
    for sku in old_map.keys()|new_map.keys():
        if old_map.get(sku)!=new_map.get(sku):changed.append({'sku':sku,'before':old_map.get(sku),'after':new_map.get(sku)})
    meta_changes=[]
    if o['revision']>1:
        for field in ['delivery','payment']:
            old_value=o.get('committed_'+field)
            if old_value!=o[field]:meta_changes.append({'field':field,'before':old_value,'after':o[field]})
    version={'metadata_changes':meta_changes,'revision':o['revision'],'time':now(),'lines':copy.deepcopy(o['lines']),'total':o['total'],'changes':changed,'delivery':o['delivery'],'payment':o['payment']}
    o['versions'].append(version)
    c=customer(s,o['phone'])
    credit_delta=(number(o['total']) if o['payment']=='credit' else D(0))-(old_total if o.get('committed_payment')=='credit' else D(0))
    c['credit_balance_pkr']=money(number(c['credit_balance_pkr'])+credit_delta)
    c['last_order']={'items':[{k:l[k] for k in ['sku','quantity','unit']} for l in o['lines']], 'time':now()}
    o['committed_payment']=o['payment'];o['committed_delivery']=o['delivery']
    s['ledger'].append({'time':now(),'order_id':o['id'],'revision':o['revision'],'phone':o['phone'],'sales_delta':money(number(o['total'])-old_total),'credit_delta':money(credit_delta),'payment':o['payment']})
    return confirmation(o)

def confirmation(o):
    lines='\n'.join(f'• {l["name"]}: {l["quantity"]} {l["unit"]} × Rs {l["unit_price"]} = Rs {l["subtotal"]}' for l in o['lines'])
    changed_names=[c['sku'] for c in o['versions'][-1]['changes']] if o['revision']>1 else []
    changed_names.extend(f'{c["field"]}: {c["before"]} to {c["after"]}' for c in o['versions'][-1].get('metadata_changes',[]))
    changes='\nChanged: '+', '.join(changed_names) if changed_names else ''
    return f'Order {o["id"]} confirmed · v{o["revision"]}\n{lines}\nTotal: Rs {o["total"]}\nPayment: {o["payment"]} · Delivery: {o["delivery"]}{changes}\nShukriya!'

def draft_from_lines(o):
    return [{'item':l['name'],'sku':l['sku'],'quantity':l['quantity'],'unit':l['unit'],'confidence':1,'locked_price':l['unit_price']} for l in o['lines']]

def apply_items(s,o,ex):
    c=customer(s,o['phone'])
    if not o['question'] and o['revision']:o['draft']=draft_from_lines(o)
    if ex.get('whole_order_reference'):
        previous=c.get('last_order',{}).get('items',[])
        if not previous:return ask(o,'empty','I have no previous order for this number. What would you like?')
        ex['items']=[{'item':s['catalog'][l['sku']]['name'],'sku_hint':l['sku'],'quantity':l['quantity'],'unit':l['unit'],'reference_last':True,'confidence':1,'operation':'set'} for l in previous if l['sku'] in s['catalog']]
    for raw in ex.get('items',[]):
        raw=copy.deepcopy(raw)
        raw['item']=str(raw.get('item','')).strip()[:200]
        raw['confidence']=max(0,min(1,float(raw.get('confidence',0))))
        candidates=matches(s,raw,c)
        candidate_ids=[p['sku'] for p in candidates]
        idx=next((i for i,l in enumerate(o['draft']) if l.get('sku') in candidate_ids or l['item'].lower()==raw['item'].lower()),None)
        if raw.get('operation')=='remove':
            if idx is not None:o['draft'].pop(idx)
            continue
        if idx is not None:
            old=o['draft'][idx]
            quantity_missing=raw.get('quantity') is None
            if raw.get('quantity') is None and not raw.get('reference_last'):raw['quantity']=old.get('quantity')
            if not raw.get('unit') and quantity_missing:raw['unit']=old.get('unit','')
            if raw.get('operation')=='add' and raw.get('quantity') is not None and old.get('sku'):
                p=s['catalog'][old['sku']]
                a=normalize_quantity(raw,p);b=normalize_quantity(old,p)
                if a is not None and b is not None:raw['quantity']=qty(a+b);raw['unit']=p['unit']
            if old.get('sku') in candidate_ids:raw['sku']=old['sku']
            o['draft'][idx]=raw
        else:o['draft'].append(raw)
    if ex.get('payment') in ['cash','credit']:o['payment']=ex['payment']
    if ex.get('delivery'):o['delivery']=str(ex['delivery'])[:200]
    o['credit_approval']=None
    for d in s['decisions']:
        if d['order_id']==o['id'] and d['kind']=='credit' and d['status']=='pending':d['status']='superseded'
    return quote(s,o)

def answer(s,o,value,learn=False):
    q=o.get('question')
    if not q: return 'There is no pending question. Send your next order or edit.'
    value=str(value).strip();v=value.lower();kind=q['kind'];i=q.get('index')
    yes=v in ['yes','ok','okay','confirm','haan','han','ji','yes please','ہاں','جی','theek hai']
    if kind=='confirm':
        if yes:return commit(s,o)
        if v in ['cancel','no','nahi']:return cancel_draft(s,o)
        return q['text']
    if kind=='owner':
        if v=='cash':
            o['payment']='cash'
            for d in s['decisions']:
                if d['order_id']==o['id'] and d['kind']=='credit' and d['status']=='pending':d['status']='superseded'
            return quote(s,o)
        return q['text']
    if i is None:return q['text']
    raw=o['draft'][i]
    if v=='remove':o['draft'].pop(i)
    elif kind in ['match','substitute']:
        options=[a['value'] for a in q['options']]
        picked=next((sku for sku in options if sku.lower()==v or (sku in s['catalog'] and v in s['catalog'][sku]['name'].lower())),None)
        if yes and kind=='substitute' and len(options)==2:picked=options[0]
        if not picked or picked not in s['catalog']:return q['text']
        if learn:s['corrections'][raw['item'].lower()]=picked
        raw['sku']=picked;raw['memory_ok']=True
    elif kind=='memory':
        if not yes:return q['text']
        raw['memory_ok']=True
    elif kind=='confidence':
        if not yes:return q['text']
        raw['reviewed']=True
    elif kind=='unit':
        valid=[x['value'] for x in q['options']]
        unit_reply=re.fullmatch(r'(\d+(?:\.\d+)?)\s+([a-z]+)',v)
        if unit_reply:raw['quantity']=unit_reply.group(1);v=unit_reply.group(2)
        normalized={'pieces':'piece','eggs':'piece','dozens':'dozen','packs':'pack'}.get(v,v)
        if normalized not in valid:return q['text']
        raw['unit']=normalized
    elif kind in ['quantity','sanity']:
        if kind=='sanity' and yes:raw['sanity_ok']=True
        else:
            m=re.fullmatch(r'(\d+(?:\.\d+)?)\s*([\w]+)?',v)
            if not m:return q['text']
            raw['quantity']=m.group(1);raw['unit']=m.group(2) or s['catalog'][raw['sku']]['unit'];raw.pop('sanity_ok',None)
    return quote(s,o)

def cancel_draft(s,o):
    for d in s['decisions']:
        if d['order_id']==o['id'] and d['kind']=='credit' and d['status']=='pending':d['status']='superseded'
    if o['revision']:
        o['draft']=draft_from_lines(o);o['question']=None;o['status']='new';o['payment']=o['committed_payment'];o['delivery']=o['committed_delivery']
        return 'Draft changes discarded. Your confirmed order is unchanged.'
    o['status']='cancelled';o['question']=None
    return 'Draft cancelled. Stock and credit were not changed.'

def process(s,phone,ex,media_hash=None):
    c=customer(s,phone);o=active_order(s,phone)
    text=ex.get('transcript','')
    intent=ex.get('intent','question')
    signature=hashlib.sha256((re.sub(r'\s+',' ',text.lower().strip())+(media_hash or '')).encode()).hexdigest()
    if intent in ['order','edit']:
        duplicate=next((m for m in reversed(s['messages']) if m['phone']==phone and m.get('signature')==signature and (datetime.fromisoformat(now())-datetime.fromisoformat(m['time'])).total_seconds()<=120),None)
        if duplicate:
            message(s,phone,'customer',text,duplicate=True)
            return message(s,phone,'assistant','This matches a message from the last two minutes. I have not created another order.',risk='duplicate')['text']
    message(s,phone,'customer',text,signature=signature if intent in ['order','edit'] else None)
    if intent in ['complaint','question']:
        if not o:o=new_order(s,phone)
        flag(s,o,'complaint' if intent=='complaint' else 'question',text)
        result='I’ve sent your message to the shopkeeper. Your order and stock are unchanged.'
    elif intent=='cancel':result=cancel_draft(s,o) if o and o['status']!='packed' else 'Please ask the shopkeeper to cancel a packed order.'
    elif intent in ['confirm','answer']:
        result=answer(s,o,'yes' if intent=='confirm' else (ex.get('answer') or text)) if o else 'Please send the items you would like first.'
    elif o and o['status']=='packed':
        flag(s,o,'packed_edit','Customer requested an edit after packing: '+text,ex)
        result='Your order is already packed. I’ve asked the shopkeeper to review this change; the packed order is unchanged.'
    else:
        if not o:o=new_order(s,phone)
        result=apply_items(s,o,ex)
    message(s,phone,'assistant',result,order_id=o['id'] if o else None)
    return result

def decide(s,decision_id,approve):
    d=next((d for d in s['decisions'] if d['id']==decision_id),None)
    if not d or d['status']!='pending':raise ValueError('This decision has already been handled.')
    o=s['orders'][d['order_id']]
    if not approve:
        d['status']='rejected'
        result='The shopkeeper declined this request.'
        if d['kind']=='credit':
            o['payment']='cash';result+=' '+quote(s,o)
    elif d['kind']=='credit':
        if o.get('question',{}).get('kind')!='owner':raise ValueError('This credit request is no longer current.')
        d['status']='approved';o['credit_approval']=d['payload']['fingerprint'];result=quote(s,o)
    elif d['kind']=='packed_edit':
        if o['status']!='packed':raise ValueError('Order status changed; review the current order first.')
        d['status']='approved';o['status']='new'
        result='The shopkeeper approved reopening the packed order. '+apply_items(s,o,d['payload'])
    else:
        d['status']='resolved';result='The shopkeeper has reviewed your message.'
    message(s,o['phone'],'assistant',result,order_id=o['id'])
    return result
