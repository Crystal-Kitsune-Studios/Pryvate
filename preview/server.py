#!/usr/bin/env python3
"""Single-user localhost-only preview. Never expose this service publicly."""
import argparse, getpass, json, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote
import pipbot, phishing, local_ai, optout, ledger, recheck, inbox, checklist

PORT=8765
HOST='127.0.0.1'
ROOT=Path(__file__).resolve().parent / 'site'
MAX_REQUEST=32_000
SLOT=threading.BoundedSemaphore(2)

class Server(ThreadingHTTPServer):
    daemon_threads=True
    def __init__(self,addr,handler,key=None,mail_password=None):
        super().__init__(addr,handler); self.tavily_key=key; self.ledger=ledger.Ledger(); self.requests=optout.Requests(mail_password,self.ledger)

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass # Do not log requests, query strings, email text, or keys.
    def headers_safe(self, status, content_type, length):
        self.send_response(status);self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(length));self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff');self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.end_headers()
    def send_bytes(self,status,body,ctype):
        self.headers_safe(status,ctype,len(body));self.wfile.write(body)
    def send_json(self,status,obj):
        self.send_bytes(status,json.dumps(obj,ensure_ascii=True).encode(),'application/json; charset=utf-8')
    def valid_host(self):
        return self.headers.get('Host','').lower() in {f'127.0.0.1:{PORT}',f'localhost:{PORT}'}
    def do_GET(self):
        if not self.valid_host(): return self.send_json(403,{'error':'Invalid host.'})
        if self.path in ('/','/index.html'): path,ctype=ROOT/'index.html','text/html; charset=utf-8'
        elif self.path=='/fox.webp': path,ctype=ROOT/'fox.webp','image/webp'
        elif self.path=='/privacy.html': path,ctype=ROOT/'privacy.html','text/html; charset=utf-8'
        else: return self.send_json(404,{'error':'Not found.'})
        try: return self.send_bytes(200,path.read_bytes(),ctype)
        except OSError: return self.send_json(500,{'error':'Site file is unavailable.'})
    def do_POST(self):
        if not self.valid_host(): return self.send_json(403,{'error':'Invalid host.'})
        host=self.headers.get('Host','').lower()
        if self.headers.get('Origin','')!='http://'+host: return self.send_json(403,{'error':'Invalid origin.'})
        if self.headers.get('Content-Type','').split(';')[0].strip().lower()!='application/json': return self.send_json(415,{'error':'JSON required.'})
        if self.path not in ('/api/search','/api/email','/api/ask','/api/optout/preview','/api/optout/send','/api/history','/api/recheck','/api/inbox','/api/checklist/add','/api/checklist/update'): return self.send_json(404,{'error':'Not found.'})
        try:
            n=int(self.headers.get('Content-Length','-1'))
            if n<0 or n>MAX_REQUEST: return self.send_json(413,{'error':'Input is too large.'})
            data=json.loads(self.rfile.read(n).decode('utf-8'))
            if not isinstance(data,dict): raise ValueError()
        except (ValueError,UnicodeError,json.JSONDecodeError): return self.send_json(400,{'error':'Invalid input.'})
        if not SLOT.acquire(blocking=False): return self.send_json(429,{'error':'Pip is busy; please wait.'})
        try:
            if self.path=='/api/search': return self.search(data)
            if self.path=='/api/email': return self.email(data)
            if self.path=='/api/ask': return self.ask(data)
            if self.path=='/api/history': return self.send_json(200,{'requests':self.server.ledger.summaries(),'brokers':checklist.public_brokers()})
            if self.path=='/api/checklist/add':
                self.server.ledger.add_manual(checklist.build_entry(data))
                return self.send_json(200,{'requests':self.server.ledger.summaries(),'brokers':checklist.public_brokers()})
            if self.path=='/api/checklist/update':
                eid,act=data.get('id'),data.get('action')
                if not isinstance(eid,str) or not isinstance(act,str): raise pipbot.PipError('Invalid request.')
                self.server.ledger.act_manual(eid,act)
                return self.send_json(200,{'requests':self.server.ledger.summaries(),'brokers':checklist.public_brokers()})
            if self.path=='/api/recheck':
                only=data.get('ids'); only=set(only) if isinstance(only,list) and all(isinstance(i,str) for i in only) else None
                done=recheck.run(self.server.ledger,force=True,only=only)
                return self.send_json(200,{'checked':len(done),'requests':self.server.ledger.summaries()})
            if self.path=='/api/inbox':
                if not self.server.requests.password: raise pipbot.PipError('Start Pip with --mailcow-mail to read her inbox.')
                return self.send_json(200,{'messages':inbox.fetch_recent(self.server.requests.password)})
            if self.path=='/api/optout/preview': return self.send_json(200,self.server.requests.prepare(data))
            return self.send_json(200,self.server.requests.send(data))
        except (pipbot.PipError,ledger.LedgerError) as e: return self.send_json(400,{'error':str(e)})
        except Exception: return self.send_json(500,{'error':'Pip could not complete the request.'})
        finally: SLOT.release()
    def search(self,data):
        if data.get('consent') is not True: return self.send_json(400,{'error':'Consent is required.'})
        broker_id=data.get('broker'); provider=data.get('provider')
        if (not isinstance(broker_id,str) or (broker_id not in pipbot.BROKERS and broker_id not in ('web', 'brokers')) or provider not in ('searxng','tavily')
                or (broker_id in ('web', 'brokers') and provider != 'tavily')):
            return self.send_json(400,{'error':'Invalid broker or provider.'})
        domains = None
        if 'broker_group' in data:
            if broker_id != 'brokers':
                return self.send_json(400,{'error':'Invalid broker search group.'})
            domains = pipbot.broker_search_group(data['broker_group'])
        name=data.get('name'); place=data.get('place','')
        extras=[data.get(field,'') for field in ('address','birthday','phone')]
        if not all(isinstance(value,str) for value in (name,place,*extras)):
            return self.send_json(400,{'error':'Invalid search fields.'})
        name=pipbot.clean_identity(name,'Name',True); place=pipbot.clean_identity(place,'Location')
        extras=[pipbot.clean_identity(value,label) for value,label in zip(extras,('Address','Birth date','Phone'))]
        if any(extras) and data.get('sensitive_consent') is not True:
            return self.send_json(400,{'error':'Consent is required to send address, birth date or phone to the search provider.'})
        if extras[1]:
            from datetime import date
            try:
                if date.fromisoformat(extras[1]).isoformat() != extras[1]: raise ValueError()
            except ValueError:
                return self.send_json(400,{'error':'Enter a valid birth date.'})
        broker=pipbot.BROKERS.get(broker_id)
        query=pipbot.make_query(broker,name,place) if broker else ' '.join(filter(None,(name,place)))
        query=' '.join((query,*filter(None,extras)))
        if provider=='tavily':
            if not self.server.tavily_key: return self.send_json(400,{'error':'Tavily is not enabled. Restart with --tavily and enter your key in the server terminal.'})
            if broker_id == 'brokers':
                results=pipbot.search_tavily(query, None, self.server.tavily_key,
                                             domains=domains if domains is not None else pipbot.BROKER_SEARCH_DOMAINS)
            else:
                results=pipbot.search_tavily(query,broker,self.server.tavily_key)
        else: results=pipbot.search(query,broker)
        candidates=[{'title':pipbot.terminal_text(x['title']),'url':pipbot.terminal_text(x['url']),'snippet':pipbot.terminal_text(x['snippet']),
                     'broker_domain':pipbot.broker_search_domain(x['url'])} for x in results[:20]]
        visible=candidates if data.get('review') is True else [x for x in candidates if pipbot.name_in_title(x['title'],name)]
        notes=[f'{name}: {reason}' for name,reason in results.engine_notes]
        response={'raw':results.raw_count,'accepted':len(results),'unavailable':results.unavailable,'notes':notes,'results':visible,'review':data.get('review') is True,'optout':broker.optout if broker else None}
        if domains is not None: response['broker_group'] = data['broker_group']
        self.send_json(200,response)
    def email(self,data):
        text=data.get('message','')
        if not isinstance(text,str) or not text.strip() or len(text)>20_000: return self.send_json(400,{'error':'Enter email text (up to 20,000 characters). Do not include attachments.'})
        raw=text.encode('utf-8'); report=phishing.report(raw); ai=None; warning=None
        if data.get('ai') is True:
            try: ai=local_ai.review(raw)
            except ValueError: warning='Local AI unavailable. The offline report is still available.'
        self.send_json(200,{'report':report,'ai':ai,'warning':warning})

    def ask(self,data):
        question=data.get('question')
        search=data.get('search')
        if search is not None:
            if not isinstance(search,dict) or not isinstance(search.get('results'),list) or len(search['results'])>20:
                return self.send_json(400,{'error':'Invalid search context.'})
            fields=('name','place','broker')
            if any(not isinstance(search.get(k),str) or len(search[k])>100 for k in fields):
                return self.send_json(400,{'error':'Invalid search context.'})
            results=[]
            for item in search['results']:
                if not isinstance(item,dict) or any(not isinstance(item.get(k),str) or len(item[k])>limit for k,limit in (('title',160),('snippet',300))):
                    return self.send_json(400,{'error':'Invalid search context.'})
                results.append({'title':item['title'],'snippet':item['snippet']})
            search={k:search[k] for k in fields}
            search['results']=results[:10]
        dashboard=None
        if data.get('dashboard') is True:
            entries=self.server.ledger.summaries()
            counts={}
            for entry in entries:
                state=entry['state']
                counts[state]=counts.get(state,0)+1
            dashboard={'total':len(entries),'states':counts}
        try:
            answer=local_ai.ask(question,dashboard,search)
        except ValueError as e:
            return self.send_json(400,{'error':str(e)})
        self.send_json(200,{'answer':answer})

def main():
    parser=argparse.ArgumentParser(description='Local-only Pryvate website preview');parser.add_argument('--tavily',action='store_true',help='Prompt once for Tavily API key (stored in memory only)');parser.add_argument('--mailcow-mail',action='store_true',help='Enable sending through local Mailcow and prompt for Pip mailbox password');args=parser.parse_args()
    key=None
    if args.tavily:
        if not sys.stdin.isatty(): raise SystemExit('A terminal is required for hidden key entry.')
        key=getpass.getpass('Tavily API key (hidden; blank disables Tavily): ').strip() or None
    password=None
    if args.mailcow_mail:
        if not sys.stdin.isatty(): raise SystemExit('A terminal is required for hidden password entry.')
        password=getpass.getpass('Pip Mailcow mailbox password (hidden; blank disables sending): ') or None
    server=Server((HOST,PORT),Handler,key,password)
    print(f'Pryvate preview: http://{HOST}:{PORT} — localhost only. Do NOT publish this service.',flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt: pass
    finally:server.server_close()
if __name__=='__main__': main()
