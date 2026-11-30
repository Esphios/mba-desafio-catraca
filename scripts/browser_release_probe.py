#!/usr/bin/env python3
"""Planned black-box acceptance probe, steps 2–16; requires completed app + Playwright.
Run against a fresh, disposable local demo with default gateway delays. Never uses DB writes.
"""
import argparse
import concurrent.futures
import datetime as dt
import json
import threading
import time
import traceback
import urllib.error
import urllib.request
from urllib.parse import urlencode, urljoin
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo
from playwright.sync_api import sync_playwright, expect

CARDS={'fast_ok':'4000000000000001','fast_no':'4000000000000002','slow_ok':'4000000000000003','slow_no':'4000000000000004'}
SEED={'A':('gestao.a@example.test','LocalA-2026!'),'B':('gestao.b@example.test','LocalB-2026!'),'P':('pessoa@example.test','LocalP-2026!')}

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None

def run(args):
    web=args.web.rstrip('/');api=args.api.rstrip('/')+'/api/partner';nonce=uuid.uuid4().hex[:10]
    out=Path(args.evidence);out.mkdir(parents=True,exist_ok=False)
    evidence=[]
    def record(step,message,**fields):
        item={'step':step,'utc':dt.datetime.now(dt.timezone.utc).isoformat(),'result':message,**fields}
        evidence.append(item);(out/'observations.json').write_text(json.dumps(evidence,ensure_ascii=False,indent=2));print(f'{step}: {message}',flush=True)
    def http(path,method='GET',body=None,key=args.key,raw=None):
        headers={'Accept':'application/json'}
        if key is not None:headers['X-Api-Key']=key
        if body is not None or raw is not None:headers['Content-Type']='application/json'
        data=raw if raw is not None else json.dumps(body).encode() if body is not None else None
        request=urllib.request.Request(api+path,data=data,headers=headers,method=method)
        opener=urllib.request.build_opener(NoRedirect())
        try:
            with opener.open(request,timeout=15) as response: code,payload=response.status,response.read()
        except urllib.error.HTTPError as exc:code,payload=exc.code,exc.read()
        return code,json.loads(payload)
    def catalog():
        code,items=http('/events');assert code==200 and isinstance(items,list),(code,items)
        for x in items:
            assert set(x)=={'id','name','startsAt','priceCents','availableSeats'},x
            assert type(x['priceCents']) is int and type(x['availableSeats']) is int,x
        return {x['id']:x for x in items}
    def buy(eid,card,email=None):
        start=time.monotonic();code,data=http(f'/events/{eid}/purchases','POST',{'buyerEmail':email or f'partner-{uuid.uuid4().hex[:12]}@example.test','cardNumber':card})
        assert code==202 and set(data)=={'ticketId','code','status'} and data['status']=='pending',(code,data)
        return start,data
    def ticket(tid):
        code,data=http(f'/tickets/{tid}');assert code==200 and set(data)=={'ticketId','code','eventId','status','checkedIn'},(code,data)
        assert data['ticketId']==tid and type(data['checkedIn']) is bool,data
        return data
    def wait_ticket(tid,want,deadline):
        while time.monotonic()<=deadline:
            data=ticket(tid)
            if data['status']==want:
                assert time.monotonic()<=deadline,(tid,'observed too late');return data
            time.sleep(.1)
        raise AssertionError(f'{tid}: expected {want}, last {ticket(tid)}')
    def wait_until(start,seconds):time.sleep(max(0,start+seconds-time.monotonic()))
    def sign_in(page, email, password):
        page.goto(web+'/conta/entrar/')
        page.get_by_label('E-mail',exact=True).fill(email)
        page.get_by_label('Senha',exact=True).fill(password)
        page.get_by_role('button',name='Entrar',exact=True).click()
        expect(page.get_by_role('button',name='Sair',exact=True)).to_be_visible()

    def login(page, who):
        sign_in(page, *SEED[who])

    def owner_post(page, url, fields):
        csrf = page.locator('input[name="csrfmiddlewaretoken"]').first.get_attribute('value')
        assert csrf
        return page.request.post(url, form=fields, headers={'X-CSRFToken':csrf}, max_redirects=0)
    def mixed_burst(page, event_id, buyer_email):
        page.goto(web+f'/eventos/{event_id}/')
        card = page.get_by_label('Número do cartão',exact=True)
        form = card.locator('xpath=ancestor::form')
        csrf = form.locator('input[name="csrfmiddlewaretoken"]').get_attribute('value')
        cookies = '; '.join(
            f"{cookie['name']}={cookie['value']}" for cookie in page.context.cookies(web)
        )
        assert csrf and cookies
        purchase_url = urljoin(web, form.get_attribute('action'))
        data = urlencode({
            'csrfmiddlewaretoken':csrf, card.get_attribute('name'):CARDS['fast_ok'],
        }).encode()
        request = urllib.request.Request(purchase_url, method='POST', data=data, headers={
            'Cookie':cookies,
            'Content-Type':'application/x-www-form-urlencoded',
        })
        barrier = threading.Barrier(2,timeout=5)

        def web_buy():
            barrier.wait()
            opener = urllib.request.build_opener(NoRedirect())
            try:
                with opener.open(request,timeout=10) as response:
                    return response.status, response.headers.get('Location'), response.read()
            except urllib.error.HTTPError as error:
                return error.code, error.headers.get('Location'), error.read()

        def partner_buy():
            barrier.wait()
            return http(f'/events/{event_id}/purchases','POST',{
                'buyerEmail':buyer_email,'cardNumber':CARDS['fast_ok'],
            })

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            web_request = pool.submit(web_buy)
            partner_request = pool.submit(partner_buy)
            return web_request.result(), partner_request.result()

    def form(page,name,cap,price,date):
        for label,value in [('Nome',name),('Início',date),('Local','Sala de teste'),('Lotação',str(cap)),('Preço',price)]:page.get_by_label(label,exact=True).fill(value)
    today = dt.datetime.now(ZoneInfo('America/Sao_Paulo'))
    next_month = today.replace(day=28) + dt.timedelta(days=4)
    future = next_month.replace(day=2, hour=19, minute=30, second=0, microsecond=0).strftime('%Y-%m-%dT%H:%M')
    past = (today - dt.timedelta(days=1)).strftime('%Y-%m-%dT%H:%M')
    def create(page,tag,cap,price,publish=False):
        name=f'{tag}-{nonce}';page.goto(web+'/gestao/eventos/novo/');form(page,name,cap,price,future);page.get_by_role('button',name='Criar evento',exact=True).click();expect(page.get_by_test_id('event-management')).to_be_visible();url=page.url
        eid=url.rstrip('/').split('/')[-1];assert eid and eid!='novo'
        if publish:page.get_by_role('button',name='Publicar',exact=True).click()
        return name,eid,url
    def panel(page,url,expected):
        page.goto(url)
        for field,val in zip(['confirmed','pending','checkins','available','revenue','refunded'],expected):expect(page.get_by_test_id('metric-'+field)).to_have_text(str(val),timeout=3000)
    def admission(page,url,code,msg):
        page.goto(url);page.get_by_label('Código do ingresso',exact=True).fill(code);page.get_by_role('button',name='Validar entrada',exact=True).click();expect(page.get_by_test_id('admission-result')).to_have_text(msg)
    def denied(page,url,name):
        response=page.goto(url);assert response is not None
        assert response.status in (403,404) or '/conta/entrar/' in page.url,(response.status,page.url)
        assert page.get_by_text(name,exact=True).count()==0 and page.get_by_test_id('event-management').count()==0
    def screenshot(page,label):page.screenshot(path=str(out/f'{label}.png'),full_page=True)
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        contexts=[]
        def newpage():
            ctx=browser.new_context();contexts.append(ctx);return ctx.new_page()
        a,b,participant,anonymous,seed_p=[newpage() for _ in range(5)]
        try:
            login(a,'A');login(b,'B');login(seed_p,'P')
            if args.verify_seeds:
                record(17,'all three seed accounts authenticated after restart')
                return
            name,e1,url=create(a,'E1',2,'100,00')
            a.get_by_role('button',name='Sair',exact=True).click()
            expect(a.get_by_role('link',name='Entrar',exact=True)).to_be_visible()
            a.goto(web+'/')
            assert a.get_by_text(name,exact=True).count()==0 and e1 not in catalog()
            record(2,'draft hidden after logout',event=e1)
            login(a,'A')
            a.goto(web+'/gestao/eventos/novo/');badname=f'Invalid-{nonce}';form(a,badname,2,'10,00',past);a.get_by_role('button',name='Criar evento',exact=True).click();assert a.get_by_test_id('event-management').count()==0;a.goto(web+'/gestao/eventos/');assert a.get_by_text(badname,exact=True).count()==0;record(3,'past rejected')
            a.goto(url);a.get_by_role('button',name='Publicar',exact=True).click();assert catalog()[e1]['availableSeats']==2 and catalog()[e1]['priceCents']==10000;anonymous.goto(web+'/');expect(anonymous.get_by_text(name,exact=True)).to_be_visible();record(4,'published',event=e1,available_seats=2,price_cents=10000)
            participant.goto(web+'/conta/cadastro/')
            email = f'person-{nonce}@example.test'
            participant.get_by_label('Nome',exact=True).fill('Pessoa teste')
            participant.get_by_label('E-mail',exact=True).fill(email)
            participant.get_by_label('Senha',exact=True).fill('LocalTest-2026!')
            participant.get_by_role('button',name='Criar conta',exact=True).click()
            sign_in(participant, email, 'LocalTest-2026!')
            participant.goto(web+f'/eventos/{e1}/')
            participant.get_by_label('Número do cartão',exact=True).fill(CARDS['fast_ok'])
            start = time.monotonic()
            participant.get_by_role('button',name='Comprar',exact=True).click()
            assert participant.url == web+'/meus-ingressos/'
            expect(participant.get_by_test_id('ticket-status')).to_have_text('pendente',timeout=1500)
            c1 = participant.get_by_test_id('ticket-code').inner_text().strip()
            assert len(c1)==12 and all(char in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789' for char in c1)
            while time.monotonic()<start+5:
                participant.reload();status=participant.get_by_test_id('ticket-status').inner_text().strip()
                if status=='confirmado':break
                time.sleep(.1)
            else:raise AssertionError('web ticket not confirmed within 5s')
            confirmed_at=time.monotonic();assert confirmed_at<=start+5;expect(participant.get_by_text(name,exact=True)).to_be_visible();screenshot(participant,'05-ticket');panel(a,url,(1,0,0,1,'R$ 100,00',0));record(5,'web pending and confirmed, panel incremented',code=c1,confirmation_elapsed_s=confirmed_at-start)
            t2_at,t2=buy(e1,CARDS['slow_no']);assert catalog()[e1]['availableSeats']==0;record(6,'partner pending consumes last seat',ticket=t2['ticketId'],code=t2['code'],observed_elapsed_s=time.monotonic()-t2_at)
            assert http(f'/events/{e1}/purchases','POST',{'buyerEmail':'full@example.test','cardNumber':CARDS['fast_ok']})==(409,{'error':'sold_out'})
            participant.goto(web+'/')
            sold_card = participant.get_by_test_id('event-card').filter(has_text=name)
            expect(sold_card.get_by_text('Ingressos esgotados',exact=True)).to_be_visible()
            assert time.monotonic()<t2_at+30
            record(7,'signed-in participant sees sold-out event before slow decline',status=409,elapsed_s=time.monotonic()-t2_at)
            wait_until(t2_at,45);assert ticket(t2['ticketId'])['status']=='declined' and catalog()[e1]['availableSeats']==1;decline_at=time.monotonic();t3_at,t3=buy(e1,CARDS['fast_ok']);wait_ticket(t3['ticketId'],'confirmed',t3_at+5);record(8,'decline freed seat',ticket=t3['ticketId'],code=t3['code'],decline_recheck_s=decline_at-t2_at,confirmation_elapsed_s=time.monotonic()-t3_at)
            a.goto(url);form(a,name,1,'100,00',future);a.get_by_role('button',name='Salvar',exact=True).click();assert catalog()[e1]['availableSeats']==0;a.goto(url);expect(a.get_by_label('Lotação',exact=True)).to_have_value('2');form(a,name,3,'150,00',future);a.get_by_role('button',name='Salvar',exact=True).click();assert catalog()[e1]['priceCents']==15000 and catalog()[e1]['availableSeats']==1;t4_at,t4=buy(e1,CARDS['fast_ok']);wait_ticket(t4['ticketId'],'confirmed',t4_at+5);panel(a,url,(3,0,0,0,'R$ 350,00',0));screenshot(a,'09-panel');record(9,'historical revenue correct',ticket=t4['ticketId'],code=t4['code'],revenue_cents=35000)
            admission(a,url,c1,'Entrada liberada');admission(a,url,c1,'Ingresso já utilizado');admission(a,url,t2['code'],'Ingresso não confirmado');admission(a,url,'ZZZZZZZZ','Ingresso inválido para este evento');panel(a,url,(3,0,1,0,'R$ 350,00',0));record(10,'check-in cases')
            b.goto(web+'/gestao/eventos/')
            assert b.get_by_text(name,exact=True).count()==0
            denied(b,url,name)
            name2,created_e2,url2=create(b,'E2',1,'20,00',True)
            e2=next(row['id'] for row in catalog().values() if row['name']==name2)
            assert e2==created_e2
            t_at,t=buy(e2,CARDS['fast_ok'])
            wait_ticket(t['ticketId'],'confirmed',t_at+5)
            denied(seed_p,url,name)
            denied(anonymous,url,name)
            admission(a,url,t['code'],'Ingresso inválido para este evento')
            record(11,'owner isolation and foreign code after E2 discovery via API',
                   event=e2,ticket=t['ticketId'],code=t['code'])
            name3,e3,url3=create(a,'E3',5,'50,00',True);a.goto(url3);t5_at,t5=buy(e3,CARDS['slow_ok']);t6_at,t6=buy(e3,CARDS['fast_ok']);wait_ticket(t6['ticketId'],'confirmed',t6_at+5);assert ticket(t5['ticketId'])['status']=='pending';cancel_at=time.monotonic();assert cancel_at<t5_at+30;a.get_by_role('button',name='Cancelar evento',exact=True).click();assert time.monotonic()<t5_at+30;record(12,'cancel submitted before slow payment',event=e3,slow_ticket=t5['ticketId'],slow_code=t5['code'],fast_ticket=t6['ticketId'],fast_code=t6['code'],cancel_elapsed_s=cancel_at-t5_at)
            assert e3 not in catalog()
            anonymous.goto(web+'/')
            assert anonymous.get_by_text(name3,exact=True).count()==0
            assert http(f'/events/{e3}/purchases','POST',{'buyerEmail':'late@example.test','cardNumber':CARDS['fast_ok']})==(404,{'error':'event_not_available'})
            wait_ticket(t5['ticketId'],'cancelled',cancel_at+10)
            wait_ticket(t6['ticketId'],'refunded',cancel_at+10)
            propagation_s = time.monotonic()-cancel_at
            a.goto(url3)
            assert a.get_by_role('button',name='Salvar',exact=True).count()==0
            edit = owner_post(a, url3+'editar/', {
                'name':name3, 'venue':'Sala de teste', 'capacity':'5',
                'price':'50,00', 'starts_at':future,
            })
            assert edit.status==409, ('cancelled edit', edit.status)
            record(13,'cancel propagated and direct edit rejected',edit_status=edit.status,propagation_s=propagation_s)

            wait_until(t5_at,45)
            assert ticket(t5['ticketId'])['status']=='cancelled'
            assert ticket(t6['ticketId'])['status']=='refunded'
            panel(a,url3,(0,0,0,0,'R$ 0,00',1))
            assert a.get_by_label('Código do ingresso',exact=True).count()==0
            direct = owner_post(a, url3+'entrada/', {'code':t6['code']})
            assert direct.status==302, ('cancelled check-in', direct.status)
            a.goto(url3)
            expect(a.get_by_test_id('admission-result')).to_have_text('Evento cancelado')
            expect(a.get_by_text('Evento cancelado',exact=True).first).to_be_visible()
            assert ticket(t6['ticketId'])['checkedIn'] is False
            screenshot(a,'14-cancelled')
            record(14,'late result and direct check-in left cancellation intact',elapsed_s=time.monotonic()-t5_at)
            for tag in ('E4','E5'):
                _,eid,manage=create(a,tag,5,'10,00',True);barrier=threading.Barrier(30,timeout=15)
                def burst(i):
                    barrier.wait();started=time.monotonic();result=http(f'/events/{eid}/purchases','POST',{'buyerEmail':f'load-{tag}-{nonce}-{i}@example.test','cardNumber':CARDS['fast_ok']});return started,result
                with concurrent.futures.ThreadPoolExecutor(max_workers=30) as pool:results=list(pool.map(burst,range(30)))
                accepted=[x for _,(status,x) in results if status==202];rejected=[x for _,(status,x) in results if status==409];assert len(accepted)==5 and len(rejected)==25 and all(x=={'error':'sold_out'} for x in rejected)
                assert all(set(x)=={'ticketId','code','status'} and x['status']=='pending' for x in accepted);assert len({x['ticketId'] for x in accepted})==len({x['code'] for x in accepted})==5
                deadline=min(started for started,_ in results)+10
                for x in accepted:wait_ticket(x['ticketId'],'confirmed',deadline)
                panel(a,manage,(5,0,0,0,'R$ 50,00',0));assert time.monotonic()<=deadline;record(15,'concurrency verified',event=eid,accepted=5,sold_out=25,panel_elapsed_s=time.monotonic()-(deadline-10))
            absent=str(uuid.uuid4());paths=[('/events','GET',None),(f'/events/{absent}/purchases','POST',b'{'),(f'/tickets/{absent}','GET',None)]
            for key in (None,args.key+'-wrong'):
                for path,method,raw in paths:assert http(path,method,key=key,raw=raw)==(401,{'error':'unauthorized'})
            assert http(f'/events/{absent}/purchases','POST',raw=b'{')==(422,{'error':'invalid_request'});assert http(f'/events/{absent}/purchases','POST',{'buyerEmail':'bad@example.test','cardNumber':'123'})==(422,{'error':'invalid_request'});assert http(f'/tickets/{absent}')==(404,{'error':'ticket_not_found'});record(16,'API negative cases')
            if args.integrated:
                panel(a,url,(3,0,1,0,'R$ 350,00',0))
                a.get_by_role('button',name='Cancelar evento',exact=True).click()
                assert http(f'/events/{e1}/purchases','POST',{
                    'buyerEmail':'closed-web-event@example.test','cardNumber':CARDS['fast_ok'],
                })==(404,{'error':'event_not_available'})
                anonymous.goto(web+'/')
                assert anonymous.get_by_text(name,exact=True).count()==0
                participant.goto(web+'/meus-ingressos/')
                web_ticket_row = participant.get_by_test_id('ticket-list').locator('li').filter(has_text=c1)
                expect(web_ticket_row.get_by_test_id('ticket-status')).to_have_text('estornado')
                web_id = web_ticket_row.get_attribute('data-ticket-id')
                assert web_id and str(uuid.UUID(web_id))==web_id
                screenshot(participant,'x14-web-refunded')
                record('X14','web purchase checked in and visible as refunded',event=e1,code=c1,ticket=web_id)

                assert catalog()[e2]['availableSeats']==0
                panel(b,url2,(1,0,0,0,'R$ 20,00',0))
                admission(b,url2,t['code'],'Entrada liberada')
                assert ticket(t['ticketId'])['checkedIn'] is True
                b.get_by_role('button',name='Cancelar evento',exact=True).click()
                assert e2 not in catalog()
                assert http(f'/events/{e2}/purchases','POST',{
                    'buyerEmail':'closed-partner-event@example.test','cardNumber':CARDS['fast_ok'],
                })==(404,{'error':'event_not_available'})
                partner_after = ticket(t['ticketId'])
                assert partner_after['status']=='refunded' and partner_after['checkedIn'] is True
                panel(b,url2,(0,0,0,0,'R$ 0,00',1))
                screenshot(b,'x15-partner-refunded')
                record('X15','partner purchase checked in and readable after refund',event=e2,ticket=t['ticketId'],code=t['code'])

                mixed_name,mixed_id,mixed_url=create(a,'X16',1,'15,00',True)
                mixed_started = time.monotonic()
                web_result, partner_result=mixed_burst(participant,mixed_id,email)
                web_status, web_location, web_body = web_result
                api_status, api_body = partner_result
                assert (web_status,api_status) in ((302,409),(409,202)), (web_status,api_status)
                if web_status==302:
                    assert web_location=='/meus-ingressos/' and api_body=={'error':'sold_out'}
                    participant.goto(web+'/meus-ingressos/')
                    winner = participant.get_by_test_id('ticket-list').locator('li').filter(has_text=mixed_name)
                    winner_id = winner.get_attribute('data-ticket-id')
                else:
                    assert 'Ingressos esgotados' in web_body.decode()
                    assert set(api_body)=={'ticketId','code','status'} and api_body['status']=='pending'
                    winner_id = api_body['ticketId']
                assert winner_id and catalog()[mixed_id]['availableSeats']==0
                assert wait_ticket(winner_id,'confirmed',mixed_started+5)['eventId']==mixed_id

                cross_channel = ticket(web_id)
                assert cross_channel['eventId']==e1 and cross_channel['code']==c1
                assert cross_channel['status']=='refunded' and cross_channel['checkedIn'] is True
                same_email_name,same_email_event,_=create(a,'X16-isolation',1,'16,00',True)
                isolated_at,isolated=buy(same_email_event,CARDS['fast_ok'],email)
                wait_ticket(isolated['ticketId'],'confirmed',isolated_at+5)
                participant.goto(web+'/meus-ingressos/')
                assert participant.get_by_text(same_email_name,exact=True).count()==0
                assert participant.get_by_text(isolated['code'],exact=True).count()==0
                if web_status==302:
                    expect(participant.get_by_text(mixed_name,exact=True)).to_be_visible()
                else:
                    assert participant.get_by_text(mixed_name,exact=True).count()==0
                panel(a,mixed_url,(1,0,0,0,'R$ 15,00',0))
                record('X16','one mixed-channel purchase and session-based ticket ownership',
                       event=mixed_id,web_status=web_status,api_status=api_status,
                       web_ticket=web_id,partner_ticket_same_email=isolated['ticketId'])
        except Exception as exc:
            last_step = evidence[-1]['step'] if evidence else 1
            probe_frames = [frame for frame in traceback.extract_tb(exc.__traceback__)
                            if frame.filename == __file__]
            record('failure',type(exc).__name__,after_step=last_step,
                   probe_lines=[frame.lineno for frame in probe_frames])
            raise RuntimeError(f'Flow failed after step {last_step}: {type(exc).__name__}') from None
        finally:
            for ctx in contexts:ctx.close()
            browser.close()
    covered = 'steps 2–16 and X14–X16' if args.integrated else 'steps 2–16'
    print(f'PASS {covered}. Lifecycle and repository checks run outside this probe.')

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--web',required=True);p.add_argument('--api',required=True);p.add_argument('--key',required=True);p.add_argument('--evidence',required=True,help='New empty output path (must not exist)');p.add_argument('--integrated',action='store_true');p.add_argument('--verify-seeds',action='store_true');run(p.parse_args())
if __name__=='__main__':main()
