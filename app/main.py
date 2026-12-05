import copy
import csv
import hashlib
import hmac
import io
import json
import os
import re
import threading
import time
from urllib.parse import urlparse
from fastapi import FastAPI, UploadFile, File, Form, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from . import engine as E, language as L, store as S, whatsapp as W
from .invoices import invoice

app=FastAPI(title='Kiryana Copilot',description='Local hackathon shop operations app')
app.mount('/static',StaticFiles(directory=S.ROOT/'static'),name='static')
chat_lock=threading.Lock()

def _basic_ok(header,password):
    import base64
    try:
        scheme,_,blob=header.partition(' ')
        if scheme.lower()!='basic':return False
        _,_,given=base64.b64decode(blob).decode().partition(':')
    except Exception:return False
    return hmac.compare_digest(given.encode(),password.encode())

ABOUT='''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Kiryana Copilot</title>
<style>body{font-family:system-ui,sans-serif;max-width:640px;margin:12vh auto;padding:0 20px;line-height:1.6;color:#1f2d27}h1{margin-bottom:0}</style></head><body>
<h1>Kiryana Copilot</h1><p><em>Less back-and-forth. Better orders.</em></p>
<p>Kiryana Copilot helps neighbourhood grocery shops in Pakistan take orders in English, Urdu or Roman Urdu, check stock and credit, and send customers a final grocery list PDF on WhatsApp.</p>
<p>Food and grocery &middot; Pakistan</p></body></html>'''

@app.get('/about')
def about():return Response(ABOUT,media_type='text/html')

@app.get('/healthz')
def healthz():return {'ok':True}

@app.middleware('http')
async def local_only(request,call_next):
    host=request.headers.get('host','').split(':')[0]
    if request.url.path=='/webhooks/whatsapp':return await call_next(request)
    if host not in ['127.0.0.1','localhost','testserver']:
        password=os.getenv('KIRYANA_ACCESS_PASSWORD','')
        if os.getenv('KIRYANA_PUBLIC')!='1' or len(password)<8:
            return JSONResponse({'detail':'This demo is local-only.'},status_code=403)
        if request.url.path not in ('/healthz','/about') and not _basic_ok(request.headers.get('authorization',''),password):
            return Response('Login required',status_code=401,headers={'WWW-Authenticate':'Basic realm="Kiryana Copilot"'})
    origin=request.headers.get('origin')
    if request.method not in ['GET','HEAD'] and origin and urlparse(origin).netloc!=request.headers.get('host'):
        return JSONResponse({'detail':'Cross-origin write blocked.'},status_code=403)
    if int(request.headers.get('content-length','0') or 0)>16*1024*1024:
        return JSONResponse({'detail':'Maximum upload is 15 MB.'},status_code=413)
    response=await call_next(request)
    response.headers['X-Content-Type-Options']='nosniff'
    return response

@app.exception_handler(ValueError)
async def validation_error(request,exc):return JSONResponse({'detail':str(exc)},status_code=400)

@app.get('/')
def home():return FileResponse(S.ROOT/'static/index.html')

@app.get('/api/state')
def state():
    s=S.snapshot();cfg=L.settings();today=S.now()[:10]
    s['summary']={'sales':E.money(sum(E.number(x['sales_delta']) for x in s['ledger'] if x['time'].startswith(today))),
                  'credit':E.money(sum(E.number(c['credit_balance_pkr']) for c in s['customers'].values())),
                  'pending':sum(d['status']=='pending' for d in s['decisions']),
                  'orders':sum(o['revision']>0 and o['status']!='cancelled' for o in s['orders'].values())}
    s['settings']={'configured':bool(cfg['key']),'model':cfg['model'],'whatsapp':'Sending PDFs via WhatsApp Cloud API' if W.configured() else 'Demo inbox · WhatsApp sending not configured','whatsapp_configured':W.configured()}
    return s

@app.post('/api/settings')
def configure(body:dict):
    cfg=L.settings();key=str(body.get('key') or cfg['key']).strip();model=str(body.get('model') or cfg['model']).strip()
    if not re.fullmatch(r'[A-Za-z0-9._-]+',model):raise ValueError('Invalid model name.')
    if '\n' in key or '\r' in key:raise ValueError('Invalid key.')
    target=S.ROOT/'.env'
    keep=[l for l in (target.read_text().splitlines() if target.exists() else []) if '=' in l and l.split('=',1)[0].strip() not in ('GEMINI_API_KEY','GEMINI_MODEL')]
    fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    with os.fdopen(fd,'w') as f:f.write('\n'.join([f'GEMINI_API_KEY={key}',f'GEMINI_MODEL={model}']+keep)+'\n')
    os.chmod(target,0o600)
    return {'ok':True,'configured':bool(key)}

@app.post('/api/settings/test')
def test_model():
    ex,trace=L.extract('1 kg sugar',None,None,{'catalog':list(S.snapshot()['catalog'].values()),'question':None})
    return {'ok':True,'trace':trace,'extraction':ex}

def handle_chat(phone,text,media,mime):
    phone=E.normalize_phone(phone)
    with chat_lock:
        snap=S.snapshot();c=snap['customers'].get(phone);o=E.active_order(snap,phone)
        context={'catalog':list(snap['catalog'].values()),'customer':c,'active_order':o,
                 'question':o.get('question') if o else None,
                 'recent_messages':[{'role':m['role'],'text':m['text']} for m in snap['messages'] if m['phone']==phone][-8:]}
        started=time.monotonic()
        try:
            ex,trace=L.extract(text,media,mime,context)
            with S.transaction() as s:
                reply=E.process(s,phone,ex,hashlib.sha256(media).hexdigest() if media else None)
                order=E.active_order(s,phone)
                trace.update(id=E.uid(),time=S.now(),phone=phone,input_type=mime if media else 'text',extracted=ex,
                             steps=['receive','model extraction' if trace['provider']=='Gemini' else 'local rule extraction','route '+ex['intent'],'return reply'],
                             normalized_draft=copy.deepcopy(order.get('draft',[])) if order else [],
                             calculated_lines=copy.deepcopy(order.get('preview',[])) if order and order.get('question',{} ) and order['question']['kind'] in ['confirm','owner'] else [],
                             stock_changes={sku:{'before':snap['catalog'].get(sku,{}).get('stock'),'after':p['stock']} for sku,p in s['catalog'].items() if snap['catalog'].get(sku,{}).get('stock')!=p['stock']},
                             question=order.get('question') if order else None,risk_flags=[d['kind'] for d in s['decisions'] if d['phone']==phone and d['status']=='pending'])
                if 'matches a message' in reply:trace['risk_flags'].append('duplicate')
                if order and order.get('question') and order['question']['kind'] in ['sanity','unit']:trace['risk_flags'].append(order['question']['kind'])
                s['traces'].append(trace)
            deliver_id=order['id'] if order else None
        except ValueError as exc:
            with S.transaction() as s:
                s['traces'].append({'id':E.uid(),'time':S.now(),'phone':phone,'input_type':mime or 'text','error':str(exc),'tokens':None,'latency_ms':round((time.monotonic()-started)*1000)})
            raise
    if deliver_id:W.auto_deliver(deliver_id)
    return {'reply':reply}

@app.post('/api/chat')
async def chat(phone:str=Form(...),text:str=Form(''),media:UploadFile|None=File(None)):
    if len(text)>15000:raise ValueError('Please keep a message under 15,000 characters.')
    raw=await media.read(15*1024*1024+1) if media else None
    if raw and len(raw)>15*1024*1024:raise ValueError('Maximum upload is 15 MB.')
    if not text.strip() and not raw:raise ValueError('Enter a message or attach a voice note/photo.')
    mime=(media.content_type or '').split(';')[0] if media else None
    if raw and not (mime.startswith('image/') or mime.startswith('audio/') or mime=='video/webm'):
        raise ValueError('Upload an image or audio file.')
    if mime=='video/webm':mime='audio/webm'
    return await run_in_threadpool(handle_chat,phone,text,raw,mime)

@app.post('/api/orders/{oid}/answer')
def answer(oid:str,body:dict):
    with S.transaction() as s:
        if oid not in s['orders']:raise ValueError('Order not found.')
        o=s['orders'][oid]
        E.message(s,o['phone'],'customer',str(body['value']))
        result=E.answer(s,o,body['value'],bool(body.get('learn')))
        E.message(s,o['phone'],'assistant',result,order_id=oid)
        s['traces'].append({'id':E.uid(),'time':S.now(),'phone':o['phone'],'provider':'deterministic engine','tokens':0,'latency_ms':0,'input_type':'clarification answer','answer':str(body['value']),'question_after':copy.deepcopy(o['question']),'revision':o['revision'],'lines':copy.deepcopy(o.get('preview',[])),'total':o.get('preview_total'),'steps':['apply explicit customer answer','recheck remaining draft','return reply']})
    W.auto_deliver(oid)
    return {'reply':result}

@app.post('/api/orders/{oid}/status')
def change_status(oid:str,body:dict):
    with S.transaction() as s:
        o=s['orders'].get(oid)
        if not o:raise ValueError('Order not found.')
        target=body.get('status')
        if not o['revision'] or o['question']:raise ValueError('Resolve and confirm the draft before changing status.')
        if (o['status'],target) not in [('new','packed'),('packed','delivered')]:raise ValueError('Invalid order status transition.')
        o['status']=target;o['updated_at']=S.now()
        E.message(s,o['phone'],'assistant',f'Order {oid} is now {target}.',order_id=oid)
    return {'ok':True}

@app.post('/api/decisions/{did}')
def decision(did:str,body:dict):
    with S.transaction() as s:result=E.decide(s,did,bool(body.get('approve')))
    return {'reply':result}

@app.post('/api/catalog/{sku}')
def update_product(sku:str,body:dict):
    with S.transaction() as s:
        p=s['catalog'].get(sku)
        if not p:raise ValueError('Product not found.')
        for field in ['price_pkr','stock','bulk_min','bulk_price_pkr']:
            if field in body:
                if body[field] is None and field.startswith('bulk'):p[field]=None;continue
                v=E.number(body[field])
                if v<0:raise ValueError('Prices and stock cannot be negative.')
                p[field]=E.money(v) if 'price' in field else E.qty(v)
    return {'ok':True}

@app.post('/api/import')
def import_data(body:dict):
    kind=body.get('kind');records=body.get('records')
    if kind not in ['catalog','customers'] or not isinstance(records,list) or len(records)>1000:raise ValueError('Choose catalog or customers and upload a JSON array (max 1000 records).')
    with S.transaction() as s:
        for record in records:
            r=copy.deepcopy(record)
            if kind=='catalog':
                for f in ['sku','name','aliases','unit','price_pkr','stock']:
                    if f not in r:raise ValueError(f'Missing catalog field: {f}')
                if not isinstance(r['aliases'],list) or not all(isinstance(a,str) for a in r['aliases']):raise ValueError('Aliases must be strings.')
                if r['unit'] not in ['kg','dozen','pack','piece']:raise ValueError('Supported units: kg, dozen, pack, piece.')
                for f in ['price_pkr','stock','bulk_min','bulk_price_pkr']:
                    if r.get(f) is not None and E.number(r[f])<0:raise ValueError(f'{f} cannot be negative.')
                if bool(r.get('bulk_min'))!=bool(r.get('bulk_price_pkr')):raise ValueError('Bulk threshold and price must be supplied together.')
                s['catalog'][r['sku']]=r
            else:
                r['phone']=E.normalize_phone(r['phone'])
                for f in ['credit_limit_pkr','credit_balance_pkr']:
                    if E.number(r.get(f,0))<0:raise ValueError('Credit values cannot be negative.')
                    r[f]=E.money(r.get(f,0))
                r.setdefault('name',r['phone']);r.setdefault('type','household');r.setdefault('last_order',{'items':[]})
                s['customers'][r['phone']]=r
    return {'ok':True,'count':len(records)}

@app.get('/api/orders/{oid}/invoice')
def pdf(oid:str,lang:str='en'):
    s=S.snapshot();o=s['orders'].get(oid)
    if not o:raise ValueError('Order not found.')
    data=invoice(o,s['customers'][o['phone']],s['catalog'],lang)
    return Response(data,media_type='application/pdf',headers={'Content-Disposition':f'attachment; filename="{oid}-v{o["revision"]}-{lang}.pdf"'})

@app.post('/api/orders/{oid}/whatsapp')
def send_whatsapp(oid:str,body:dict|None=None):
    lang=(body or {}).get('lang')
    return {'delivery':W.deliver(oid,lang=lang,force=True)}

@app.get('/webhooks/whatsapp')
def whatsapp_verify(request:Request):
    q=request.query_params;token=W.config()['verify_token']
    if token and q.get('hub.mode')=='subscribe' and hmac.compare_digest(q.get('hub.verify_token',''),token):
        return Response(q.get('hub.challenge',''),media_type='text/plain')
    return JSONResponse({'detail':'Verification failed.'},status_code=403)

@app.post('/webhooks/whatsapp')
async def whatsapp_status(request:Request):
    raw=await request.body()
    if len(raw)>1024*1024:return JSONResponse({'detail':'Too large.'},status_code=413)
    if not W.verify_signature(W.config()['app_secret'],raw,request.headers.get('x-hub-signature-256','')):
        return JSONResponse({'detail':'Bad signature.'},status_code=403)
    try:payload=json.loads(raw)
    except ValueError:return JSONResponse({'detail':'Bad JSON.'},status_code=400)
    return {'updated':await run_in_threadpool(W.apply_status_webhook,payload)}

@app.get('/api/orders/{oid}/confirmation')
def order_confirmation(oid:str):
    s=S.snapshot();o=s['orders'].get(oid)
    if not o or not o['revision']:raise ValueError('Confirm the order first.')
    return {'text':E.confirmation(o),'phone':o['phone']}

@app.get('/api/export/{kind}')
def export(kind:str,date:str|None=None):
    s=S.snapshot()
    if kind=='traces':return Response(json.dumps(s['traces'],ensure_ascii=False,indent=2),media_type='application/json',headers={'Content-Disposition':'attachment; filename="traces.json"'})
    if kind=='stock':rows=list(s['catalog'].values());fields=['sku','name','unit','price_pkr','stock','bulk_min','bulk_price_pkr']
    elif kind=='ledger':
        date=date or S.now()[:10];rows=[x for x in s['ledger'] if x['time'].startswith(date)];fields=['time','order_id','revision','phone','sales_delta','credit_delta','payment']
    elif kind=='credit':rows=list(s['customers'].values());fields=['phone','name','credit_limit_pkr','credit_balance_pkr']
    else:raise ValueError('Unknown export.')
    out=io.StringIO();writer=csv.DictWriter(out,fieldnames=fields,extrasaction='ignore');writer.writeheader()
    for row in rows:
        # Prevent spreadsheet formula execution when importing customer-controlled strings.
        safe={k:('\''+str(v) if k not in ['price_pkr','stock','bulk_min','bulk_price_pkr','sales_delta','credit_delta','credit_limit_pkr','credit_balance_pkr'] and isinstance(v,str) and v.startswith(('=','+','-','@')) else v) for k,v in row.items()}
        writer.writerow(safe)
    return Response('\ufeff'+out.getvalue(),media_type='text/csv',headers={'Content-Disposition':f'attachment; filename="{kind}.csv"'})

@app.post('/api/corrections')
def correction(body:dict):
    alias=str(body.get('alias','')).strip().lower();sku=body.get('sku')
    if not alias or len(alias)>200:raise ValueError('Enter the customer’s item name.')
    with S.transaction() as s:
        if sku not in s['catalog']:raise ValueError('Choose a catalog item.')
        s['corrections'][alias]=sku
        s['traces'].append({'id':E.uid(),'time':S.now(),'phone':'owner','provider':'owner correction','input_type':'correction','latency_ms':0,'tokens':0,'alias':alias,'sku':sku})
    return {'ok':True}
