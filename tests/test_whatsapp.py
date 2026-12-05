import hashlib, hmac, json
import httpx
import pytest
from fastapi.testclient import TestClient
from app import store as S, language as L, whatsapp as W
from app.main import app

REAL=httpx.Client
CFG={'token':'t','phone_id':'123','version':'v21.0','app_secret':'sek','verify_token':'vt','lang':'en'}

@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.setattr(S,'DB',tmp_path/'shop.sqlite3')
    monkeypatch.setattr(L,'settings',lambda:{'key':'','model':'offline'})
    monkeypatch.setattr(W,'config',lambda:dict(CFG))
    with TestClient(app) as c:yield c

def mock_graph(monkeypatch,handler):
    monkeypatch.setattr(W.httpx,'Client',lambda **kw:REAL(transport=httpx.MockTransport(handler),**kw))

def ok_handler(calls):
    def h(req):
        calls.append(req)
        if req.url.path.endswith('/media'):return httpx.Response(200,json={'id':'M1'})
        return httpx.Response(200,json={'contacts':[{'wa_id':'923005550192'}],'messages':[{'id':'wamid.1'}]})
    return h

def err(code,status=400,msg='x'):
    def h(req):
        if req.url.path.endswith('/media'):return httpx.Response(200,json={'id':'M1'})
        return httpx.Response(status,json={'error':{'code':code,'message':msg}})
    return h

def order(client,phone='+923005550192'):
    client.post('/api/chat',data={'phone':phone,'text':'3 kg cheeni'})
    oid=next(iter(client.get('/api/state').json()['orders']))
    return oid

def confirm(client,oid):return client.post(f'/api/orders/{oid}/answer',json={'value':'yes'})

def wa(client,oid):return client.get('/api/state').json()['orders'][oid].get('whatsapp')

def test_confirmation_sends_pdf_once(client,monkeypatch):
    calls=[];mock_graph(monkeypatch,ok_handler(calls))
    oid=order(client);assert wa(client,oid) is None  # draft: nothing sent
    confirm(client,oid)
    assert wa(client,oid)['status']=='sent' and len(calls)==2
    assert b'%PDF-' in calls[0].content and calls[1].headers['authorization']=='Bearer t'
    assert json.loads(calls[1].content)['to']=='923005550192'
    client.post('/api/chat',data={'phone':'+923005550192','text':'thanks'})
    assert len(calls)==2  # no duplicate send

def test_not_on_whatsapp(client,monkeypatch):
    mock_graph(monkeypatch,err(131026));oid=order(client);assert confirm(client,oid).status_code==200
    w=wa(client,oid);assert w['status']=='not_on_whatsapp' and not w['retryable']
    state=client.get('/api/state').json();assert state['orders'][oid]['revision']==1  # order still confirmed

def test_invalid_number_never_calls_api(client,monkeypatch):
    calls=[];mock_graph(monkeypatch,ok_handler(calls))
    oid=order(client,'+92300123');confirm(client,oid)
    assert wa(client,oid)['status']=='invalid_number' and not calls

def test_not_configured(client,monkeypatch):
    monkeypatch.setattr(W,'config',lambda:{**CFG,'token':''})
    oid=order(client);confirm(client,oid);assert wa(client,oid)['status']=='not_configured'

def test_network_error_then_retry(client,monkeypatch):
    def boom(req):raise httpx.ConnectError('down')
    mock_graph(monkeypatch,boom);oid=order(client);confirm(client,oid)
    assert wa(client,oid)['status']=='network_error'
    calls=[];mock_graph(monkeypatch,ok_handler(calls))
    r=client.post(f'/api/orders/{oid}/whatsapp',json={});assert r.json()['delivery']['status']=='sent' and wa(client,oid)['attempts']==2

def test_manual_send_requires_confirmed_order(client,monkeypatch):
    mock_graph(monkeypatch,ok_handler([]));oid=order(client)
    assert client.post(f'/api/orders/{oid}/whatsapp',json={}).status_code==400

def test_webhook_failure_and_signature(client,monkeypatch):
    mock_graph(monkeypatch,ok_handler([]));oid=order(client);confirm(client,oid)
    body=json.dumps({'entry':[{'changes':[{'value':{'statuses':[{'id':'wamid.1','status':'failed','errors':[{'code':131026,'title':'Message undeliverable'}]}]}}]}]}).encode()
    assert client.post('/webhooks/whatsapp',content=body,headers={'x-hub-signature-256':'sha256=bad'}).status_code==403
    sig='sha256='+hmac.new(b'sek',body,hashlib.sha256).hexdigest()
    assert client.post('/webhooks/whatsapp',content=body,headers={'x-hub-signature-256':sig}).json()['updated']==1
    assert wa(client,oid)['status']=='not_on_whatsapp'
    assert client.get('/webhooks/whatsapp?hub.mode=subscribe&hub.verify_token=vt&hub.challenge=42').text=='42'
    assert client.get('/webhooks/whatsapp?hub.mode=subscribe&hub.verify_token=no&hub.challenge=42').status_code==403

def test_number_check():
    assert W.check_number('+923005550192')[1] is None
    for bad in ['', '+92300', '+921234567890', 'abc', '+0123456789']:assert W.check_number(bad)[1]

def test_saving_gemini_settings_keeps_whatsapp_vars(client,tmp_path,monkeypatch):
    monkeypatch.setattr(S,'ROOT',tmp_path);monkeypatch.setattr(L,'settings',lambda:{'key':'','model':'m'})
    (tmp_path/'.env').write_text('GEMINI_API_KEY=old\nWHATSAPP_TOKEN=abc\n')
    assert client.post('/api/settings',json={'key':'new','model':'gemini-2.5-flash'}).status_code==200
    text=(tmp_path/'.env').read_text();assert 'GEMINI_API_KEY=new' in text and 'WHATSAPP_TOKEN=abc' in text
