#!/usr/bin/env python3
"""Pip: a small, consent-first people-search discovery assistant."""
from __future__ import annotations
import argparse, getpass, ipaddress, json, os, re, sys, time, unicodedata
from dataclasses import dataclass
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler

VERSION='0.3.0'
ENDPOINT='http://127.0.0.1:8888/search'
MAX_RESPONSE=2_000_000
@dataclass(frozen=True)
class Broker:
    id:str
    name:str
    domain:str
    optout:str
    note:str
BROKERS={b.id:b for b in [
    Broker('spokeo','Spokeo','spokeo.com','https://www.spokeo.com/optout','Requires a listing URL; follow the official opt-out flow.'),
    Broker('whitepages','Whitepages','whitepages.com','https://www.whitepages.com/privacy/consumer-rights','Uses a listing URL in the official consumer-rights flow.'),
    Broker('truepeoplesearch','TruePeopleSearch','truepeoplesearch.com','https://www.truepeoplesearch.com/removal','Use the official removal form.'),
    Broker('fastpeoplesearch','FastPeopleSearch','fastpeoplesearch.com','https://www.fastpeoplesearch.com/optout','Use the official opt-out form.'),
    Broker('peoplefinders','PeopleFinders','peoplefinders.com','https://www.peoplefinders.com/do-not-sell','Review the official opt-out notice.'),
]}
BROKER_SEARCH_DOMAINS = tuple(b.domain for b in BROKERS.values()) + (
    'unmask.com', 'information.com', 'truthfinder.com', 'intelius.com',
    'instantcheckmate.com', 'ussearch.com', 'familytreenow.com',
    'thatsthem.com', 'searchpeoplefree.com', 'beenverified.com', 'peoplelooker.com',
    'peoplesearcher.com', 'privaterecords.net', 'checksecrets.com', 'peoplesearch123.com',
    'yellowbook.com', 'backgroundcheckers.net', 'peoplesmart.com', 'zabasearch.com',
    'mugshotlook.com', 'people.yellowpages.com', 'inmatessearcher.com', 'numberguru.com',
    'addresses.com', 'peoplesearchusa.org', 'neighborwho.com', 'anywho.com',
    'sealedrecords.net', 'reversephonelookup.com', 'privatereports.com', 'ownerly.com',
    'secretinfo.org', 'bumper.com', 'publicsearcher.com', 'personsearchers.com',
    'weinform.org', 'truthrecord.org', 'freepeoplesearch.com', 'spyfly.com',
    'kidslivesafe.com', 'searchpublicrecords.com', 'publicdatacheck.com',
    'publicinfoservices.com', 'peoplewin.com', 'publicrecordreports.com', 'lookify.io',
    'truthed.com', 'findaneighborhood.com',
    'peoplebyname.com', 'peoplewhiz.com', 'peoplefind.com', 'peoplesearchnow.com',
    'advancedbackgroundchecks.com', 'cyberbackgroundchecks.com', 'fastbackgroundcheck.com',
    'idcrawl.com', 'gladiknow.com', 'publicrecords.us', 'persopo.com',
    'peoplefinder.com', 'peoplewhizr.com', 'peoplesearch.com', 'dobsearch.com', 'privateeye.com',
    'checkpeople.com', 'mylife.com', 'infotracer.com', 'smartbackgroundchecks.com', 'socialcatfish.com',
    'usa-people-search.com', 'usphonebook.com', 'veripages.com', 'wyty.com', '411.com',
    'publicrecordsnow.com', 'recordsfinder.com', 'searchquarry.com', 'staterecords.org',
    'voterrecords.com', 'spydialer.com', 'numlookup.com', 'sync.me', 'searchusapeople.com',
    'addresssearch.com', 'americaphonebook.com', 'callersmart.com', 'affordablebackgroundchecks.com',
)
BROKER_SEARCH_GROUPS = 6
class PipError(Exception): pass
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None

def broker_search_group(index):
    if type(index) is not int or not 0 <= index < BROKER_SEARCH_GROUPS:
        raise PipError('Invalid broker search group.')
    size = (len(BROKER_SEARCH_DOMAINS) + BROKER_SEARCH_GROUPS - 1) // BROKER_SEARCH_GROUPS
    if not 1 <= size <= 300:
        raise PipError('Broker search groups are unavailable.')
    group = BROKER_SEARCH_DOMAINS[index * size:(index + 1) * size]
    if not group:
        raise PipError('Broker search group is unavailable.')
    return group

def clean_identity(value:str,label:str,required:bool=False)->str:
    value=' '.join(value.split())
    if required and not value: raise PipError(f'{label} is required.')
    if len(value)>100: raise PipError(f'{label} must be 100 characters or fewer.')
    if any(c in value for c in '"\\') or any(ord(c)<32 for c in value):
        raise PipError(f'{label} cannot include quotes, backslashes, or control characters.')
    return value

def make_query(broker:Broker,name:str,place:str='')->str:
    name=clean_identity(name,'Name',True); place=clean_identity(place,'Location')
    # Unquoted words allow middle initials and other variations in indexed listings.
    return f'site:{broker.domain} {name}'+(f' {place}' if place else '')

def approved_result(url:str,broker:Broker)->bool:
    try:
        p=urlsplit(url);host=(p.hostname or '').lower().rstrip('.')
        return (p.scheme.lower()=='https' and bool(host) and not p.username and not p.password
                and (host==broker.domain or host.endswith('.'+broker.domain)) and p.port in (None,443))
    except (ValueError,AttributeError): return False

def broker_search_domain(url):
    try:
        parts = urlsplit(url)
        host = (parts.hostname or '').lower().rstrip('.')
        if parts.scheme.lower() != 'https' or parts.username or parts.password or parts.port not in (None, 443):
            return None
        return next((domain for domain in BROKER_SEARCH_DOMAINS
                     if host == domain or host.endswith('.' + domain)), None)
    except (ValueError, TypeError, AttributeError):
        return None

def terminal_text(s):
    # Do not allow untrusted search results to control the terminal.
    return ''.join(c for c in str(s) if not unicodedata.category(c).startswith('C'))

def display_text(s,limit=300):
    # Some search providers return HTML-marked snippets; show plain text only.
    s=re.sub(r'<[^>]*>',' ',str(s or ''));s=' '.join(terminal_text(s).split());return s[:limit]

def parse_results(payload,broker:Broker):
    if not isinstance(payload,dict) or not isinstance(payload.get('results'),list):
        raise PipError('The search service returned an invalid response.')
    matches=[];seen=set()
    for item in payload['results']:
        if not isinstance(item,dict): continue
        url=item.get('url','')
        if not isinstance(url,str) or not approved_result(url,broker) or url in seen:continue
        seen.add(url);matches.append({'broker':broker.name,'title':display_text(item.get('title'),160) or 'Untitled result','url':url,'snippet':display_text(item.get('content')),'optout':broker.optout})
        if len(matches)>=50:break
    return matches

def parse_web_results(payload):
    if not isinstance(payload,dict) or not isinstance(payload.get('results'),list):
        raise PipError('The search service returned an invalid response.')
    matches=[];seen=set()
    for item in payload['results']:
        if not isinstance(item,dict): continue
        url=item.get('url')
        if not isinstance(url,str) or len(url)>1500 or any(ord(c)<33 or ord(c)==127 for c in url): continue
        try:
            parts=urlsplit(url)
            host=(parts.hostname or '').lower().rstrip('.')
            if (parts.scheme.lower()!='https' or not host or '.' not in host or parts.username or parts.password
                    or parts.port not in (None,443) or host.endswith(('.local','.localhost','.internal'))):
                continue
            try: ipaddress.ip_address(host)
            except ValueError: pass
            else: continue
            url=urlunsplit(('https',host,parts.path,'',''))
        except ValueError:
            continue
        if url in seen: continue
        seen.add(url)
        matches.append({'title':display_text(item.get('title'),160) or 'Untitled result',
                        'url':url,'snippet':display_text(item.get('content'))})
        if len(matches)>=20: break
    return matches

class SearchResults(list):
    def __init__(self, values=(), unavailable=None, raw_count=None, engine_notes=None):
        super().__init__(values)
        self.unavailable = unavailable
        self.raw_count = raw_count
        self.engine_notes = engine_notes or []

class ScanMatches(list):
    def __init__(self):
        super().__init__()
        self.diagnostics = {}

def search(query:str,broker:Broker,opener=None):
    # POST avoids putting names in the local HTTP request URL. No redirects.
    body=urlencode({'q':query,'format':'json','categories':'general','pageno':'1'}).encode()
    req=Request(ENDPOINT,data=body,headers={'Content-Type':'application/x-www-form-urlencoded','Accept':'application/json','User-Agent':'Pryvate-Pip/0.1'},method='POST')
    opener=opener or build_opener(NoRedirect())
    try:
        with opener.open(req,timeout=25) as response:
            raw=response.read(MAX_RESPONSE+1)
            if len(raw)>MAX_RESPONSE:raise PipError('Search response exceeded the size limit.')
            result=json.loads(raw.decode('utf-8'))
    except HTTPError as e:
        if e.code==403:raise PipError('SearXNG refused JSON search. Enable JSON in searxng/settings.yml and restart it.') from None
        raise PipError(f'Search service returned HTTP {e.code}.') from None
    except (URLError,TimeoutError,OSError):raise PipError('Cannot reach local SearXNG at 127.0.0.1:8888. Start it first.') from None
    except (UnicodeError,json.JSONDecodeError):raise PipError('Search service did not return valid JSON.') from None
    matches = parse_results(result,broker)
    unavailable = result.get('unresponsive_engines')
    # Count only, never print untrusted upstream error strings to the terminal.
    count = len(unavailable) if isinstance(unavailable,list) else None
    notes=[]
    if isinstance(unavailable,list):
        for entry in unavailable[:20]:
            if not isinstance(entry,(list,tuple)) or not entry: continue
            engine=re.sub(r'[^A-Za-z0-9_. -]','?',str(entry[0]))[:50]
            reason=str(entry[1]).lower() if len(entry)>1 else ''
            category='CAPTCHA' if 'captcha' in reason else ('rate limited' if 'too many' in reason or 'rate limit' in reason else 'unavailable')
            notes.append((engine,category))
    return SearchResults(matches, count, len(result['results']), notes)

def search_tavily(query:str,broker:Broker | None,api_key:str,opener=None, *, domains=None):
    # Opt-in only: no redirects, automatic fallback, retries, query parameters, or logged key.
    if not api_key or not api_key.isascii() or any(ord(c)<33 or ord(c)>126 for c in api_key):
        raise PipError('A valid Tavily API key is required.')
    payload={'query':query,'search_depth':'basic','max_results':20,
             'include_answer':False,
             'include_raw_content':False,'auto_parameters':False}
    if broker is not None and domains is not None:
        raise PipError('Select one search scope.')
    if broker is not None: payload['include_domains']=[broker.domain]
    elif domains is not None:
        if not isinstance(domains, tuple) or not domains or any(d not in BROKER_SEARCH_DOMAINS for d in domains):
            raise PipError('Invalid broker search scope.')
        payload['include_domains']=list(domains)
    req=Request('https://api.tavily.com/search',data=json.dumps(payload).encode(),
                headers={'Authorization':'Bearer '+api_key,'Content-Type':'application/json','Accept':'application/json'},method='POST')
    opener=opener or build_opener(NoRedirect())
    try:
        with opener.open(req,timeout=40) as response:
            raw=response.read(MAX_RESPONSE+1)
            if len(raw)>MAX_RESPONSE: raise PipError('Tavily response exceeded the size limit.')
            result=json.loads(raw.decode('utf-8'))
    except HTTPError as e:
        if e.code in (401,403): raise PipError('Tavily rejected the key or access (HTTP %d).' % e.code) from None
        if e.code==429: raise PipError('Tavily rate limit or quota reached (HTTP 429). No retry was made.') from None
        raise PipError(f'Tavily returned HTTP {e.code}; no retry or fallback was made.') from None
    except (URLError,TimeoutError,OSError): raise PipError('Could not reach Tavily; no fallback was made.') from None
    except (UnicodeError,json.JSONDecodeError): raise PipError('Tavily did not return valid JSON.') from None
    matches=parse_results(result,broker) if broker is not None else parse_web_results(result)
    if domains is not None:
        matches=[item for item in matches if any(
            (urlsplit(item['url']).hostname or '') == domain or
            (urlsplit(item['url']).hostname or '').endswith('.' + domain) for domain in domains)]
    return SearchResults(matches,None,len(result['results']))

from urllib.parse import unquote

def has_words(text, wanted):
    words = re.findall(r"\w+", text.casefold())
    target = re.findall(r"\w+", wanted.casefold())
    return bool(target) and any(words[i:i + len(target)] == target for i in range(len(words)))

def name_in_title(text, wanted):
    """Exact phrase, or first and last name in order with at most two words between
    (so 'Axel Thornton' in a title still matches a search for 'Axel Rainer Thornton')."""
    if has_words(text, wanted): return True
    words = re.findall(r"\w+", text.casefold())
    target = re.findall(r"\w+", wanted.casefold())
    if len(target) < 3: return False
    first, last = target[0], target[-1]
    return any(w == first and last in words[i + 1:i + 4] for i, w in enumerate(words))

def execute_scan(name,place,brokers,search_fn:Callable=search,delay=2):
    name=clean_identity(name,'Name',True);place=clean_identity(place,'Location')
    all_matches=ScanMatches(); failures=[]
    for index,b in enumerate(brokers):
        if index and delay:time.sleep(delay)
        try:
            results=search_fn(make_query(b,name,place),b)
            all_matches.extend(results)
            all_matches.diagnostics[b.name] = (len(results), getattr(results,'unavailable',None), getattr(results,'raw_count',None), getattr(results,'engine_notes',[]))
        except PipError as e:failures.append((b.name,str(e)))
    return all_matches,failures

def draft(name,email,broker):
    name=clean_identity(name,'Name',True);email=clean_identity(email,'Email')
    return (f'Subject: Request to delete my personal information\n\nHello {broker.name} privacy team,\n\n'
            'Please delete the personal information you hold about me and let me know how to opt out of its sale or sharing, where applicable. '
            'Please confirm when my request has been processed, or explain the next steps and any information you reasonably need to locate my record.\n\n'
            f'Name: {name}'+(f'\nEmail: {email}' if email else '')+f'\n\nThank you,\n{name}\n')

def choose_brokers(selection):return list(BROKERS.values()) if selection=='all' else [BROKERS[selection]]
def main():
    p=argparse.ArgumentParser(description='Pip: find possible public listings and review opt-out steps.')
    sub=p.add_subparsers(dest='command',required=True)
    sub.add_parser('brokers',help='List supported brokers and official opt-out pages')
    scan=sub.add_parser('scan',help='Search for your own possible listings (interactive)');scan.add_argument('--broker',choices=['all',*BROKERS],default='all');scan.add_argument('--provider',choices=['searxng','tavily'],default='searxng',help='Explicit provider; default searxng, never auto-fallback');scan.add_argument('--review-candidates',action='store_true',help='Show up to 20 unverified broker-domain candidates, including those rejected by local filters')
    d=sub.add_parser('draft',help='Prepare a request for you to review and send');d.add_argument('--broker',choices=list(BROKERS),required=True)
    check=sub.add_parser('check-email',help='Review a local .eml file offline (heuristics only)');check.add_argument('file',help='Path to .eml, or - to read standard input');check.add_argument('--ai',action='store_true',help='Also ask the explicitly configured local Ollama model for advisory analysis')
    args=p.parse_args()
    if args.command=='check-email':
        from phishing import report, MAX_EMAIL
        try:
            if args.file=='-': raw=sys.stdin.buffer.read(MAX_EMAIL+1)
            else:
                with open(args.file,'rb') as f: raw=f.read(MAX_EMAIL+1)
            print(report(raw))
            if args.ai:
                from local_ai import review
                print('\nLocal AI review (untrusted and fallible; email text sent to Ollama on this machine):')
                try:
                    print(review(raw))
                    print('\nAI can be wrong or manipulated by the email. Do not treat its answer as proof of safety.')
                except ValueError as e:
                    print(f'Local AI unavailable: {e}',file=sys.stderr)
                    print('The offline heuristic report above is still available.',file=sys.stderr)
                    return 2
            return 0
        except (OSError, ValueError) as e:
            raise PipError(f'Unable to review email: {e}') from None
    if args.command=='brokers':
        for b in BROKERS.values():print(f'{b.name} ({b.id})\n  {b.optout}\n  {b.note}\n')
        return 0
    if args.command=='draft':
        b=BROKERS[args.broker];print(f'Official opt-out: {b.optout}\n{b.note}\nThis draft does not submit anything. The broker may require its form.\n')
        name=clean_identity(input('Your name: '),'Name',True);email=clean_identity(input('Email (optional): '),'Email');print('\n'+draft(name,email,b));return 0
    print('Pip only searches for your own information, or with the person\'s permission.')
    if args.provider=='tavily':
        print('Provider: Tavily. Your name and optional city/state will be sent to Tavily and may be shared with its index providers. Tavily may retain and use query data; review its policy. API calls may use credits.')
    else:
        print('Provider: local SearXNG and its configured search engines. They may keep logs; use only an instance you trust.')
    print('Results are possible matches, not proof a listing is yours. No opt-out requests are sent.\n')
    if input('I understand and authorize this search [y/N]: ').strip().lower()!='y':print('No search performed.');return 0
    key=None
    if args.provider=='tavily':
        key=os.environ.get('TAVILY_API_KEY')
        if not key:
            if not sys.stdin.isatty(): raise PipError('A terminal is required for hidden key entry, or set TAVILY_API_KEY securely.')
            key=getpass.getpass('Tavily API key (input hidden): ')
        if not key: raise PipError('No Tavily key supplied; no search performed.')
    name=clean_identity(input('Name to search: '),'Name',True);place=clean_identity(input('City or state (optional): '),'Location')
    street=clean_identity(input("Street address for local filtering (optional): "),"Street address")
    brokers=choose_brokers(args.broker);print('\nSearching public search results. This can take a moment...\n')
    search_fn=(lambda q,b: search_tavily(q,b,key)) if args.provider=='tavily' else search
    matches,failures=execute_scan(name,place,brokers,search_fn=search_fn)
    diagnostics=matches.diagnostics
    candidates_all=list(matches)
    matches=[m for m in matches if name_in_title(m["title"], name) and (not street or has_words(" ".join((m["title"],m["snippet"],unquote(m["url"]))), street))]
    for b in brokers:
        items=[m for m in matches if m['broker']==b.name];print(f'=== {b.name} ===')
        if b.name in diagnostics:
            candidates, unavailable, raw_count, notes=diagnostics[b.name]
            if raw_count is not None: print(f'{raw_count} raw result(s); {candidates} accepted HTTPS broker-domain result(s) before local filters.')
            else: print(f'{candidates} accepted HTTPS broker-domain result(s) before local filters.')
            if unavailable:
                print(f'Warning: {unavailable} engine(s) unavailable; results may be incomplete.')
                for engine, category in notes: print(f'  {engine}: {category}')
                if unavailable > len(notes): print('  Additional engine details were not available.')
            elif unavailable is None: print('Upstream engine availability not reported; coverage is unknown.')
        if not items:
            if any(name == b.name for name, _ in failures): print('Search failed; no conclusion can be drawn.')
            elif b.name in diagnostics and diagnostics[b.name][0]==0: print('No accepted broker-domain results returned. This does not mean your data is absent.')
            else: print('No candidates passed the local title/address filters. This does not mean your data is absent.')
        if len(items)>10: print(f'Showing 10 of {len(items)} filtered results.')
        for i,m in enumerate(items[:10],1):
            print(f'{i}. {terminal_text(m["title"])}\n   {terminal_text(m["url"])}')
            if m['snippet']:print(f'   {m["snippet"]}')
        if args.review_candidates:
            raw_items=[m for m in candidates_all if m['broker']==b.name]
            if raw_items:
                print(f'Unverified candidates for private review (showing {min(20,len(raw_items))} of {len(raw_items)}):')
                print('These may concern other people. Do not assume they are yours; verify independently.')
                for i,m in enumerate(raw_items[:20],1):
                    print(f'  {i}. {terminal_text(m["title"])}\n     {terminal_text(m["url"])}')
                    if m['snippet']: print(f'     {terminal_text(m["snippet"])}')
        print(f'Official opt-out: {b.optout}\n{b.note}\n')
    if failures:
        print('Some searches failed:');[print(f'  {broker}: {error}') for broker,error in failures]
        return 2
    print('Review each result carefully. Do not submit identity documents unless you have verified the recipient and understand what is required.')
    return 0
if __name__=='__main__':
    try:sys.exit(main())
    except (PipError,KeyboardInterrupt,EOFError) as e:
        print('\nStopped.' if not isinstance(e,PipError) else f'Pip: {e}',file=sys.stderr);sys.exit(1)
