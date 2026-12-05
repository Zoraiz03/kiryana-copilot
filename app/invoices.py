from io import BytesIO
from html import escape
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from bidi.algorithm import get_display
import arabic_reshaper
from .store import ROOT

def invoice(order,customer,catalog,language='en'):
    if not order['revision']:raise ValueError('Confirm the order before exporting an invoice.')
    ur=language=='ur'
    font='Helvetica'
    if ur:
        if 'NotoArabic' not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont('NotoArabic',str(ROOT/'assets/NotoNaskhArabic.ttf')))
        font='NotoArabic'
    def tr(text):return get_display(arabic_reshaper.reshape(str(text))) if ur else str(text)
    styles=getSampleStyleSheet()
    body=ParagraphStyle('invoice-body',fontName=font,fontSize=11,leading=19,alignment=2 if ur else 0)
    title=ParagraphStyle('invoice-title',parent=body,fontSize=25,leading=35,textColor=colors.HexColor('#126753'))
    def para(text):return Paragraph(escape(tr(text)),body)
    out=BytesIO();doc=SimpleDocTemplate(out,rightMargin=38,leftMargin=38,topMargin=38,bottomMargin=38)
    story=[Paragraph(tr('کریانہ کوپائلٹ' if ur else 'Kiryana Copilot'),title),Spacer(1,10),
           para(('رسید' if ur else 'INVOICE')+f' · {order["id"]} · v{order["revision"]}'),
           para(customer['name']+' · '+customer['phone']),para(order['updated_at']),Spacer(1,18)]
    headers=['چیز','مقدار','قیمت','رقم'] if ur else ['Item','Quantity','Unit price','Amount']
    rows=[[para(x) for x in headers]]
    changed={c['sku'] for c in order['versions'][-1]['changes']} if order['revision']>1 else set()
    for line in order['lines']:
        p=catalog.get(line['sku'],{})
        name=p.get('name_ur',line['name']) if ur else line['name']
        rows.append([para(name),para(f'{line["quantity"]} {line["unit"]}'),para('Rs '+line['unit_price']),para('Rs '+line['subtotal'])])
    table=Table(rows,colWidths=[235,90,95,95],repeatRows=1)
    commands=[('BACKGROUND',(0,0),(-1,0),colors.HexColor('#e6f3ee')),('VALIGN',(0,0),(-1,-1),'TOP'),
              ('BOTTOMPADDING',(0,0),(-1,-1),12),('TOPPADDING',(0,0),(-1,-1),10),('LINEBELOW',(0,0),(-1,0),1,colors.HexColor('#b9d5c9'))]
    for i,l in enumerate(order['lines'],1):
        if l['sku'] in changed:commands.append(('BACKGROUND',(0,i),(-1,i),colors.HexColor('#fff1ce')))
    table.setStyle(TableStyle(commands));story.extend([table,Spacer(1,20),para(('کل رقم' if ur else 'TOTAL')+' · Rs '+order['total']),
            para(('ادائیگی' if ur else 'Payment')+' · '+order['payment']),para(('ترسیل' if ur else 'Delivery')+' · '+order['delivery'])])
    if order['revision']>1:
        story.extend([Spacer(1,14),para('تبدیلیاں' if ur else 'Revision changes (highlighted above)')])
        for change in order['versions'][-1]['changes']:
            before=change['before'];after=change['after']
            story.append(para(f'{change["sku"]}: {before["quantity"] if before else "0"} to {after["quantity"] if after else "0"}'))
    for change in order['versions'][-1].get('metadata_changes',[]):
        story.append(para(f'{change["field"]}: {change["before"]} to {change["after"]}'))
    story.extend([Spacer(1,20),para('شکریہ' if ur else 'Thank you for shopping with us.')])
    doc.build(story)
    return out.getvalue()
