from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
import argparse
import hashlib
import json
import os
from sqlite3 import OperationalError

from .domain import BenchReader, InputError, RevisionConflict
from .engine import BenchDesk, fixture_at, sample_actor

ENDPOINT = '/answer'


def ticket(raw):
    return hashlib.sha256(raw.encode()).digest()


def credentials(environment, sample):
    speakers = {}
    if key := environment.get('OPERATOR_KEY'):
        speakers[ticket(key)] = BenchReader('operator',operator=True)
    readers = json.loads(environment.get('READER_KEYS') or '{}')
    if not isinstance(readers,dict):
        raise ValueError('reader keys must be a mapping')
    for key, grant in readers.items():
        if len(key)<12 or not isinstance(grant,dict):
            raise ValueError('invalid account key')
        name, scopes = grant.get('id'),grant.get('roles',[])
        if not isinstance(name,str) or not name or not isinstance(scopes,list):
            raise ValueError('invalid account grant')
        if any(not isinstance(word,str) for word in scopes):
            raise ValueError('invalid reader scope')
        digest = ticket(key)
        if digest in speakers:
            raise ValueError('duplicate API key')
        speakers[digest] = BenchReader(name,frozenset(scopes))
    if sample:
        fixed = {ticket('field-demo-local'):sample_actor(sample),
                 ticket('field-reader-local'):BenchReader('reader',frozenset(sample['roles']))}
        if speakers.keys() & fixed.keys():
            raise ValueError('sample credentials overlap configured credentials')
        speakers.update(fixed)
    return speakers


@dataclass(frozen=True)
class Route:
    callback: object
    access: str = 'operator'
    status: int = 200


class Router:
    def __init__(self, desk, accounts):
        self.accounts = accounts
        self.routes = {
            ('GET','/healthz'):Route(lambda payload,actor:desk.store.status() | {'service':'labclause'}, 'anonymous'),
            ('GET','/routes'):Route(self.manifest,'anonymous'),
            ('GET','/versions'):Route(lambda payload,actor:{'versions':desk.store.timeline()}),
            ('POST','/publications'):Route(lambda payload,actor:desk.publication_reply(payload), status=201),
            ('POST','/publications/batch'):Route(lambda payload,actor:desk.publication_reply(payload), status=201),
            ('POST','/handover'):Route(lambda payload,actor:desk.handover(payload,actor)),
            ('POST','/rollback'):Route(lambda payload,actor:desk.rollback(payload)),
            ('POST',ENDPOINT):Route(desk.decide,'reader'),
            ('POST',ENDPOINT+'/batch'):Route(desk.batch,'reader'),
            ('POST',ENDPOINT+'/inspect'):Route(desk.diagnostics),
        }

    def manifest(self, _, actor):
        return {verb:sorted(path for candidate,path in self.routes if candidate == verb) for verb in ('GET','POST')}

    def identify(self, header):
        scheme, _, key = header.partition(' ')
        if scheme.lower() == 'bearer' and key:
            return self.accounts.get(ticket(key))
        return None

    def dispatch(self, http):
        path = urlsplit(http.path).path
        route = self.routes.get((http.command,path))
        if route is None:
            return 404,{'error':'route not found'}
        who = self.identify(http.headers.get('Authorization',''))
        if not who and route.access == 'reader':
            return 401,{'error':'valid reader credentials required'}
        if route.access == 'operator' and not (who and who.operator):
            return 403,{'error':'operator credentials required'}
        try:
            payload = http.payload() if http.command=='POST' else None
            if http.command == 'POST' and path in ('/publications', '/publications/batch') and isinstance(payload, dict):
                header_key = (http.headers.get('Idempotency-Key')
                              or http.headers.get('X-Idempotency-Key')
                              or http.headers.get('X-Request-Id'))
                if header_key and not any(payload.get(field) for field in
                                          ('idempotency_key', 'idem_key', 'dedup_key', 'batch_id')):
                    payload = {**payload, 'idempotency_key': header_key.strip()}
            result = route.callback(payload,who)
            if (isinstance(result, tuple) and len(result) == 2
                    and isinstance(result[0], int) and isinstance(result[1], dict)):
                return result
            return route.status,result
        except RevisionConflict as exc:
            return 409,{'error':str(exc)}
        except (ValueError,UnicodeError) as exc:
            return 400,{'error':str(exc)}
        except OperationalError:
            return 503,{'error':'busy release store'}


class DeskRequest(BaseHTTPRequestHandler):
    server_version = 'labclause online'

    def payload(self):
        limit = self.headers.get('Content-Length','')
        if self.headers.get_content_type() != 'application/json' or not limit.isdecimal():
            raise InputError('provide bounded JSON body')
        length = int(limit)
        if length not in range(1,512001):
            raise InputError('body length outside limits')
        def reject(token):
            raise InputError('JSON requires a finite number: '+token)
        return json.loads(self.rfile.read(length),parse_constant=reject)

    def handle_route(self):
        result, value = self.server.router.dispatch(self)
        wire = json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()
        self.send_response(result)
        for key, content in [('Content-Type','application/json; charset=utf-8'),('Content-Length',len(wire)),('Cache-Control','no-store')]:
            self.send_header(key,str(content))
        self.end_headers()
        self.wfile.write(wire)

    do_GET = handle_route
    do_POST = handle_route


def server(engine,accounts,host,port):
    http = ThreadingHTTPServer((host,port),DeskRequest)
    http.router = Router(engine,accounts)
    return http


def main():
    cli = argparse.ArgumentParser(prog='labclause service')
    cli.add_argument('--bind',default='127.0.0.1')
    cli.add_argument('--port',default=8000,type=int)
    cli.add_argument('--db',default=os.getenv('DECISION_DB') or 'state/decisions.sqlite')
    cli.add_argument('--sample',help='fixed-clock fixture')
    settings = cli.parse_args()
    fixture = fixture_at(settings.sample) if settings.sample else None
    service = BenchDesk(settings.db,(lambda:fixture['clock']) if fixture else None)
    if fixture is not None:
        service.seed(fixture)
    with server(service,credentials(os.environ,fixture),settings.bind,settings.port) as handle:
        print(f'labclause ready at {handle.server_address[0]}:{handle.server_address[1]}',flush=True)
        handle.serve_forever()


if __name__ == '__main__':
    main()
