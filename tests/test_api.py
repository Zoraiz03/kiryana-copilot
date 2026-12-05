import io
import json
import pytest
from fastapi.testclient import TestClient
from app import store as S, language as L
from app.main import app

@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.setattr(S,'DB',tmp_path/'shop.sqlite3')
    monkeypatch.setattr(L,'settings',lambda:{'key':'','model':'offline'})
    with TestClient(app) as c:yield c

def send(c,text):
    return c.post('/api/chat',data={'phone':'+923005550192','text':text})

def test_local_chat_confirm_pdf_and_exports(client):
    assert client.get('/').status_code==200
    r=send(client,'3 kg cheeni');assert r.status_code==200
    state=client.get('/api/state').json();oid=next(iter(state['orders']))
    assert state['orders'][oid]['preview_total']=='465.00'
    assert client.post(f'/api/orders/{oid}/answer',json={'value':'yes'}).status_code==200
    for lang in ['en','ur']:
        r=client.get(f'/api/orders/{oid}/invoice?lang={lang}')
        assert r.status_code==200 and r.content.startswith(b'%PDF-')
    for kind in ['stock','ledger','credit','traces']:
        assert client.get('/api/export/'+kind).status_code==200
    assert client.post(f'/api/orders/{oid}/status',json={'status':'packed'}).status_code==200
    assert send(client,'deliver tomorrow').status_code==200
    state=client.get('/api/state').json();assert state['decisions'][-1]['kind']=='packed_edit'
    assert state['orders'][oid]['delivery']=='Today'

def test_missing_key_media_fails_honestly(client):
    r=client.post('/api/chat',data={'phone':'+923005550192'},files={'media':('note.wav',b'fake audio','audio/wav')})
    assert r.status_code==400 and 'key' in r.json()['detail']
    s=client.get('/api/state').json();assert not s['orders'] and s['traces'][-1]['tokens'] is None

def test_import_and_negative_stock(client):
    p={'sku':'TEA-09','name':'Tea','unit':'pack','aliases':['chai'],'price_pkr':'321.40','stock':'7'}
    assert client.post('/api/import',json={'kind':'catalog','records':[p]}).status_code==200
    assert send(client,'2 pack chai').status_code==200
    s=client.get('/api/state').json();assert next(iter(s['orders'].values()))['preview_total']=='642.80'
    assert client.post('/api/catalog/TEA-09',json={'stock':'-1'}).status_code==400
    assert client.get('/api/state').json()['catalog']['TEA-09']['stock']=='7'

def test_cross_origin_write_blocked(client):
    r=client.post('/api/corrections',json={'alias':'x','sku':'RICE-01'},headers={'origin':'https://attacker.example'})
    assert r.status_code==403

def test_delivered_order_cannot_be_repacked(client):
    send(client,'1 kg sugar');oid=next(iter(client.get('/api/state').json()['orders']))
    client.post(f'/api/orders/{oid}/answer',json={'value':'yes'})
    assert client.post(f'/api/orders/{oid}/status',json={'status':'delivered'}).status_code==400
