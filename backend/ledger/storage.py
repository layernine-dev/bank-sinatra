"""Transactional local index of the export, including historical category paths."""
from contextlib import contextmanager
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3


class Changed(Exception):
    """The input generation moved while being read."""


def stamp(path):
    s = path.stat()
    return f'{s.st_dev}:{s.st_ino}:{s.st_ctime_ns}:{s.st_mtime_ns}:{s.st_size}'


class Index:
    def __init__(self, state: Path, folder: Path):
        self.path = state / 'ledger.sqlite'
        self.folder = folder
        self.db = None
        self.file_id = None

    def connect(self):
        # All viewer access is serialized by the server lock. A stable connection
        # lets data_version detect other writers, including commits in WAL mode.
        if self.db is not None and (not self.path.exists() or not os.path.samestat(self.file_id, self.path.stat())):
            if self.db.in_transaction:
                raise Changed
            self.db.close()
            self.db = None
        if self.db is None:
            self.db = sqlite3.connect(self.path, timeout=15, check_same_thread=False)
            self.file_id = self.path.stat()
        return self.db

    def version(self):
        db = self.connect()
        return (db, db.total_changes, db.execute('pragma data_version').fetchone()[0])

    @contextmanager
    def open(self):
        db = self.connect()
        with db:
            if db.execute('pragma user_version').fetchone()[0] > 1:
                raise RuntimeError('Database requires a newer release')
            db.execute('begin immediate')
            db.execute('create table if not exists files(name text primary key, stamp text)')
            db.execute('create table if not exists records(name text, line integer, body text, primary key(name,line))')
            db.execute('create table if not exists categories(path text primary key)')
            if not db.execute('pragma user_version').fetchone()[0]:
                db.execute('pragma user_version=1')
            yield db

    def sources(self):
        files = [self.folder / 'Konten.jsonl', *self.folder.glob('[0-9][0-9][0-9][0-9].jsonl')]
        return {p.name: stamp(p) for p in files}

    @staticmethod
    def attach_read_state(db, rows, origins):
        # Creating the table and seeding the complete first view are one transaction.
        initial = not db.execute("select 1 from sqlite_master where type='table' and name='reading'").fetchone()
        db.execute('create table if not exists reading(key text primary key, seen integer not null)')
        if 'edited' not in {r[1] for r in db.execute('pragma table_info(reading)')}:
            db.execute('alter table reading add column edited integer not null default 0')
        known = {key: (seen, edited) for key, seen, edited in db.execute('select key, seen, edited from reading')}
        new = {}
        for row in rows:
            key = row['key']
            # A row observed during a temporary ambiguity has no explicit
            # decision. A later unique predecessor can still supply its state.
            state = known.get(key, (int(initial), 0 if initial else -1))
            for prior in origins.get(key, ()):
                if prior in known and known[prior][1] > state[1]:
                    state = known[prior]
            if key not in known or state != known[key]:
                new[key] = state
            row['read'] = bool(state[0])
        db.executemany('insert or replace into reading(key,seen,edited) values(?,?,?)',
                       ((k, seen, edited) for k, (seen, edited) in new.items()))

    def refresh(self, db):
        sources = self.sources()
        old = dict(db.execute('select name,stamp from files'))
        for name in old.keys() - sources.keys():
            db.execute('delete from records where name=?', (name,))
            db.execute('delete from files where name=?', (name,))
        for name, stamp in sources.items():
            if old.get(name) == stamp:
                continue
            db.execute('delete from records where name=?', (name,))
            paths = set()
            with (self.folder / name).open(encoding='utf-8') as stream:
                for i, line in enumerate(stream):
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    if row.get('category'):
                        paths.add(json.dumps(row['category']))
                    db.execute('insert into records values(?,?,?)', (name, i, line))
            db.executemany('insert or ignore into categories values(?)', ((p,) for p in paths))
            db.execute('insert or replace into files values(?,?)', (name, stamp))
        if self.sources() != sources:
            raise Changed

    @staticmethod
    def reader(db):
        def read(path):
            for line, in db.execute('select body from records where name=? order by line', (path.name,)):
                yield json.loads(line, parse_float=Decimal)
        return read

    @staticmethod
    def categories(db):
        return [tuple(json.loads(p)) for p, in db.execute('select path from categories')]
