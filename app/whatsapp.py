"""Outbound WhatsApp delivery of the final grocery-list PDF (Meta WhatsApp Cloud API).

Network calls never run inside a SQLite transaction: the order is claimed in one transaction,
the PDF is sent with no lock held, and the outcome is recorded in a second transaction.
"""
import hashlib
import hmac
import os
import re
import httpx
from . import engine as E, store as S
from .invoices import invoice

GRAPH = 'https://graph.facebook.com'

# Meta error code -> (status, owner-facing explanation, retry may help)
ERRORS = {
    131026: ('not_on_whatsapp', 'This number is not on WhatsApp (or cannot receive messages from the shop).', False),
    131030: ('not_allowed', 'This number is not on the allowed recipient list for the WhatsApp test number. Add it in Meta developer settings or use a live number.', False),
    131047: ('window_closed', 'The customer last wrote more than 24 hours ago, so WhatsApp only allows an approved template message. Ask them to message the shop, then retry.', True),
    131049: ('declined_by_meta', 'WhatsApp declined to deliver this message to protect the customer experience. Try again later.', True),
    131000: ('send_failed', 'WhatsApp could not send the message. Try again.', True),
    131016: ('send_failed', 'WhatsApp is temporarily unavailable. Try again.', True),
    131051: ('send_failed', 'WhatsApp does not support this attachment type.', False),
    131052: ('send_failed', 'WhatsApp could not read the PDF. Try again.', True),
    131053: ('send_failed', 'WhatsApp rejected the PDF upload. Try again.', True),
    130429: ('rate_limited', 'WhatsApp rate limit reached. Wait a minute and retry.', True),
    131056: ('rate_limited', 'Too many messages to this customer. Wait and retry.', True),
    80007: ('rate_limited', 'WhatsApp rate limit reached. Wait a minute and retry.', True),
    133010: ('config_error', 'The shop WhatsApp number is not registered with the Cloud API.', False),
    190: ('config_error', 'The WhatsApp access token is invalid or expired. Update WHATSAPP_TOKEN.', False),
    10: ('config_error', 'The WhatsApp access token lacks permission. Check app permissions.', False),
    200: ('config_error', 'The WhatsApp access token lacks permission. Check app permissions.', False),
}
INVALID_NUMBER_HINT = re.compile(r'(recipient|phone number|"to"|\bto\b).*(invalid|not valid|incorrect|malformed)|invalid.*(recipient|phone)', re.I)

def config():
    values = {}
    env = S.ROOT / '.env'
    if env.exists():
        for line in env.read_text().splitlines():
            if '=' in line and not line.lstrip().startswith('#'):
                k, v = line.split('=', 1)
                values[k.strip()] = v.strip().strip('"').strip("'")
    get = lambda k, d='': os.getenv(k) or values.get(k, d)
    return {'token': get('WHATSAPP_TOKEN'), 'phone_id': get('WHATSAPP_PHONE_NUMBER_ID'),
            'version': get('WHATSAPP_API_VERSION', 'v21.0'), 'app_secret': get('WHATSAPP_APP_SECRET'),
            'verify_token': get('WHATSAPP_VERIFY_TOKEN'), 'lang': get('WHATSAPP_PDF_LANG', 'en')}

def configured(cfg=None):
    cfg = cfg or config()
    return bool(cfg['token'] and cfg['phone_id'])

def check_number(phone):
    """Offline sanity check. Returns (digits, None) or (None, reason). Cannot prove the number has WhatsApp."""
    digits = re.sub(r'\D', '', str(phone or ''))
    if not digits:
        return None, 'No phone number is saved for this customer.'
    if not 8 <= len(digits) <= 15 or digits.startswith('0'):
        return None, 'The phone number is not a valid international number (needs country code, 8–15 digits).'
    if digits.startswith('92') and not re.fullmatch(r'923\d{9}', digits):
        return None, 'Pakistani mobile numbers look like +92 3XX XXXXXXX. This one does not.'
    return digits, None

def classify(status_code, payload):
    err = (payload or {}).get('error') or {}
    code = err.get('code')
    sub = err.get('error_subcode')
    text = ' '.join(str(x) for x in [err.get('message'), err.get('error_data', {}).get('details') if isinstance(err.get('error_data'), dict) else ''] if x)
    if code in ERRORS:
        status, msg, retry = ERRORS[code]
        return {'status': status, 'error': msg, 'retryable': retry, 'code': code}
    if code == 100 and INVALID_NUMBER_HINT.search(text):
        return {'status': 'invalid_number', 'error': 'WhatsApp says this phone number is invalid.', 'retryable': False, 'code': code}
    if status_code == 401:
        return {'status': 'config_error', 'error': 'The WhatsApp access token was rejected. Update WHATSAPP_TOKEN.', 'retryable': False, 'code': code}
    if status_code == 429 or (status_code or 0) >= 500:
        return {'status': 'network_error', 'error': 'WhatsApp is temporarily unavailable. Try again shortly.', 'retryable': True, 'code': code}
    return {'status': 'send_failed', 'error': 'WhatsApp could not send the PDF' + (f' (code {code})' if code else '') + '.', 'retryable': True, 'code': code}

def send_pdf(cfg, digits, pdf, filename, caption, client=None):
    """Upload the PDF then send it. Returns a result dict; never raises for expected failures."""
    base = f'{GRAPH}/{cfg["version"]}/{cfg["phone_id"]}'
    headers = {'Authorization': f'Bearer {cfg["token"]}'}
    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(30, connect=10))
    try:
        r = client.post(base + '/media', headers=headers, data={'messaging_product': 'whatsapp', 'type': 'application/pdf'},
                        files={'file': (filename, pdf, 'application/pdf')})
        body = _json(r)
        if r.status_code >= 400 or not body.get('id'):
            return classify(r.status_code, body)
        r = client.post(base + '/messages', headers=headers, json={
            'messaging_product': 'whatsapp', 'recipient_type': 'individual', 'to': digits, 'type': 'document',
            'document': {'id': body['id'], 'filename': filename, 'caption': caption}})
        body = _json(r)
        if r.status_code >= 400:
            return classify(r.status_code, body)
        msg_id = (body.get('messages') or [{}])[0].get('id')
        if not msg_id:
            return {'status': 'send_failed', 'error': 'WhatsApp did not confirm the message.', 'retryable': True, 'code': None}
        return {'status': 'sent', 'message_id': msg_id, 'wa_id': (body.get('contacts') or [{}])[0].get('wa_id')}
    except httpx.TimeoutException:
        return {'status': 'network_error', 'error': 'WhatsApp did not respond in time. The PDF may or may not have arrived; check before retrying.', 'retryable': True, 'code': None}
    except httpx.HTTPError:
        return {'status': 'network_error', 'error': 'Could not reach WhatsApp. Check the internet connection and retry.', 'retryable': True, 'code': None}
    finally:
        if own:client.close()

def _json(response):
    try:
        data = response.json()
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}

def deliver(oid, lang=None, force=False, client=None):
    """Send the order's current confirmed PDF. Returns the stored delivery record (or None if nothing to do)."""
    cfg = config()
    lang = lang or cfg['lang']
    if lang not in ('en', 'ur'):lang = 'en'
    with S.transaction() as s:
        o = s['orders'].get(oid)
        if not o or not o['revision'] or o['question']:
            if force:raise ValueError('Confirm the order before sending the grocery list.')
            return None
        prior = o.get('whatsapp')
        if prior and prior['revision'] == o['revision'] and not force:return prior
        if prior and prior.get('status') == 'sending' and prior['revision'] == o['revision']:
            raise ValueError('This grocery list is already being sent.')
        c = s['customers'].get(o['phone'], {'name': 'Customer', 'phone': o['phone']})
        revision = o['revision']
        attempts = (prior or {}).get('attempts', 0) + 1
        record = {'revision': revision, 'status': 'sending', 'attempts': attempts, 'time': S.now(), 'error': None, 'lang': lang}
        digits, problem = check_number(o['phone'])
        if problem:record.update(status='invalid_number', error=problem, retryable=False)
        elif not configured(cfg):
            record.update(status='not_configured', retryable=False,
                          error='WhatsApp is not connected. Add WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID to .env, or share manually.')
        o['whatsapp'] = record
        if record['status'] != 'sending':
            _trace(s, o, record)
            return record
        pdf = invoice(o, c, s['catalog'], lang)
        filename = f'grocery-list-{oid}-v{revision}.pdf'
        caption = f'Your final grocery list · Order {oid}'
    result = send_pdf(cfg, digits, pdf, filename, caption, client)
    with S.transaction() as s:
        o = s['orders'][oid]
        record = {**o['whatsapp'], **result, 'time': S.now()}
        if o['whatsapp']['revision'] != revision:record['revision'] = revision
        o['whatsapp'] = record
        if result['status'] == 'sent':
            E.message(s, o['phone'], 'assistant', f'📄 Final grocery list PDF sent on WhatsApp ({oid} · v{revision}).', order_id=oid)
        _trace(s, o, record)
    return record

def _trace(s, o, record):
    s['traces'].append({'id': E.uid(), 'time': S.now(), 'phone': o['phone'], 'provider': 'WhatsApp Cloud API', 'input_type': 'pdf delivery',
                        'latency_ms': 0, 'tokens': 0, 'order_id': o['id'], 'delivery': {k: v for k, v in record.items() if k != 'message_id'},
                        'steps': ['validate number', 'upload PDF', 'send document', 'record outcome']})

def auto_deliver(oid):
    """Called after a confirmation. Must never break the chat flow."""
    try:
        return deliver(oid)
    except Exception:
        return None

def verify_signature(secret, raw, header):
    if not secret or not header or not header.startswith('sha256='):return False
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[7:])

def apply_status_webhook(payload):
    """Meta reports asynchronous failures (e.g. recipient not on WhatsApp) and delivery receipts here."""
    updates = 0
    with S.transaction() as s:
        by_msg = {o['whatsapp']['message_id']: o for o in s['orders'].values() if o.get('whatsapp', {}).get('message_id')}
        for entry in payload.get('entry', []) if isinstance(payload, dict) else []:
            for change in entry.get('changes', []):
                for st in change.get('value', {}).get('statuses', []):
                    o = by_msg.get(st.get('id'))
                    if not o:continue
                    w = o['whatsapp'];kind = st.get('status')
                    if kind == 'failed':
                        errs = st.get('errors') or [{}]
                        info = classify(None, {'error': {'code': errs[0].get('code'), 'message': errs[0].get('title') or errs[0].get('message')}})
                        w.update(status=info['status'] if info['status'] != 'send_failed' else 'failed', error=info['error'], retryable=info['retryable'], code=info['code'], time=S.now())
                        _trace(s, o, w);updates += 1
                    elif kind in ('delivered', 'read') and w['status'] in ('sent', 'delivered'):
                        w.update(status=kind, time=S.now());updates += 1
    return updates
