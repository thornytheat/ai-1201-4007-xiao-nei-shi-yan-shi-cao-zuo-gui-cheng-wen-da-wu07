from contextlib import contextmanager
from pathlib import Path
import sqlite3
import json

from .domain import PublicationView, InputError, RevisionConflict, ManualRevision, canonical, fingerprint, integer


class ProcedureHistory:
    """Temporal tables identify revisions by the release that wrote them."""

    def __init__(self, path):
        self.database = Path(path)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as cursor:
            cursor.execute('PRAGMA journal_mode = WAL')
            cursor.executescript('''
                CREATE TABLE IF NOT EXISTS notices(revision INTEGER PRIMARY KEY, opened INTEGER NOT NULL,
                    view_id INTEGER NOT NULL, notice TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS editions(view_id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS attributes(view_id INTEGER, name TEXT, contents TEXT NOT NULL,
                    PRIMARY KEY(view_id,name), FOREIGN KEY(view_id) REFERENCES editions(view_id));
                CREATE TABLE IF NOT EXISTS deliverables(token TEXT, viewer TEXT, content TEXT NOT NULL,
                    PRIMARY KEY(token,viewer));
                CREATE TABLE IF NOT EXISTS topics(viewer TEXT, dialog TEXT, revision INTEGER, permissions TEXT,
                    message INTEGER, subject TEXT, PRIMARY KEY(viewer,dialog));
                CREATE TABLE IF NOT EXISTS batch_receipts(
                    idem_key TEXT PRIMARY KEY,
                    request_fingerprint TEXT NOT NULL,
                    cursor INTEGER NOT NULL,
                    receipt TEXT NOT NULL,
                    envelope TEXT NOT NULL DEFAULT '{}',
                    created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS time_order ON notices(opened,revision);
            ''')

    @contextmanager
    def connect(self):
        handle = sqlite3.connect(self.database,isolation_level=None,timeout=8)
        handle.execute('PRAGMA foreign_keys = ON')
        try:
            yield handle
        finally:
            handle.close()

    @contextmanager
    def session(self, write=False):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN DEFERRED')
            try:
                yield db
            except BaseException:
                db.rollback()
                raise
            else:
                db.commit()

    def head(self, db):
        return db.execute('SELECT revision,opened,view_id,notice FROM notices ORDER BY revision DESC LIMIT 1').fetchone()

    def document(self,db,view):
        checks = db.execute('SELECT fingerprint FROM editions WHERE view_id=?',(view,)).fetchone()
        if checks is None:
            raise InputError('unknown edition')
        contents = db.execute('SELECT name,contents FROM attributes WHERE view_id=?',(view,))
        return checks[0],{name:json.loads(body) for name,body in contents}

    @contextmanager
    def next_release(self, expected, starts):
        integer(expected,'expected release number')
        integer(starts,'release timestamp')
        with self.session(write=True) as db:
            previous = self.head(db)
            cursor = previous[0] if previous else 0
            if cursor != expected:
                raise RevisionConflict(f'expected cursor {expected}, current {cursor}')
            if previous and starts < previous[1]:
                raise InputError('new publication precedes current activation')
            yield db,cursor+1,previous

    def publish(self, expected, at, mutate):
        with self.next_release(expected,at) as (db,point,last):
            inherited = self.document(db,last[2])[1] if last else {}
            proposed = mutate(inherited)
            try:
                hashed = fingerprint(proposed)
                columns = [(point,name,canonical(body)) for name,body in proposed.items()]
            except (ValueError,TypeError) as error:
                raise InputError('publication attributes cannot be persisted') from error
            db.execute('INSERT INTO editions VALUES (?,?)',(point,hashed))
            db.executemany('INSERT INTO attributes VALUES (?,?,?)',columns)
            db.execute("INSERT INTO notices VALUES (?,?,?,'publish')",(point,at,point))
            return PublicationView(ManualRevision(point,point,hashed),proposed)

    def rollback(self, expected, at, target):
        integer(target,'source revision',1)
        with self.next_release(expected,at) as (db,update,_):
            if target >= update:
                raise InputError('cannot select a future snapshot')
            digest, data = self.document(db,target)
            db.execute("INSERT INTO notices VALUES (?,?,?,'restore')",(update,at,target))
            return PublicationView(ManualRevision(update,target,digest),data)

    def frame(self, as_of):
        with self.session() as db:
            notice = db.execute('''SELECT revision,view_id FROM notices WHERE opened<=?
                ORDER BY opened DESC,revision DESC LIMIT 1''',(as_of,)).fetchone()
            previous = self.head(db)
            serial = previous[0] if previous else 0
            if not notice:
                return PublicationView(ManualRevision(0,0,fingerprint({})),{}),serial
            cursor,generation = notice
            sha,records = self.document(db,generation)
            return PublicationView(ManualRevision(cursor,generation,sha),records),serial

    def status(self):
        with self.connect() as db:
            prior = self.head(db)
        keys = ('cursor','effective','generation','operation')
        return {'status':'ready'} | dict(zip(keys,prior or (0,None,0,None)))

    def timeline(self):
        with self.connect() as db:
            lookup = db.execute('SELECT revision,opened,view_id,notice FROM notices ORDER BY revision DESC LIMIT 50')
            return [dict(cursor=n,at=moment,generation=version,operation=reason) for n,moment,version,reason in lookup]

    def get_batch_receipt(self, idem_key):
        with self.connect() as db:
            row = db.execute('''SELECT idem_key,request_fingerprint,cursor,receipt,envelope,created_at
                                FROM batch_receipts WHERE idem_key=?''',(idem_key,)).fetchone()
        if row is None:
            return None
        key, request_fp, cursor, receipt, envelope, created_at = row
        return {'idempotency_key': key, 'request_fingerprint': request_fp, 'cursor': cursor,
                'receipt': json.loads(receipt), 'envelope': json.loads(envelope), 'created_at': created_at}

    def save_batch_receipt(self, idem_key, request_fingerprint, cursor, receipt, envelope, created_at):
        with self.session(write=True) as db:
            db.execute('''INSERT INTO batch_receipts
                          (idem_key,request_fingerprint,cursor,receipt,envelope,created_at)
                          VALUES (?,?,?,?,?,?)
                          ON CONFLICT(idem_key) DO NOTHING''',
                       (idem_key, request_fingerprint, cursor, canonical(receipt),
                        canonical(envelope), created_at))

    def contextual_hint(self, actor, session, turn, cursor, visibility):
        with self.connect() as db:
            latest = db.execute('SELECT revision,permissions,message,subject FROM topics WHERE viewer=? AND dialog=?',
                                (actor,session)).fetchone()
        if latest is None:
            return ''
        release, scope, ordinal, phrase = latest
        return phrase if release==cursor and scope==visibility and ordinal+1==turn else ''

    def record(self, actor, request, manual_release, reply, conversation=None):
        with self.session(write=True) as db:
            sql = 'SELECT content FROM deliverables WHERE token=? AND viewer=?'
            capture = db.execute(sql,(request,actor)).fetchone()
            if capture:
                return json.loads(capture[0])
            encoded = canonical(reply)
            db.execute('INSERT INTO deliverables VALUES (?,?,?)',(request,actor,encoded))
            head = self.head(db)
            if conversation is None or head is None or head[0]!=manual_release.cursor:
                return json.loads(encoded)
            session, turn, scope, anchor = conversation
            old = db.execute('SELECT revision,message FROM topics WHERE viewer=? AND dialog=?',(actor,session)).fetchone()
            if old is None or (manual_release.cursor,turn)>old:
                db.execute('REPLACE INTO topics VALUES (?,?,?,?,?,?)',(actor,session,manual_release.cursor,scope,turn,anchor))
            return json.loads(encoded)
