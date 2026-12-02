from collections import Counter
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3

from ..model import Conflict, ContractError, Missing, encoded
from .contracts import Exposure


SETUP = '''
CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY, release_clock INTEGER NOT NULL, nonce TEXT NOT NULL,
    observed_at INTEGER NOT NULL, lane TEXT NOT NULL, integrity TEXT NOT NULL, content TEXT NOT NULL,
    UNIQUE(release_clock, nonce)
);
CREATE TABLE IF NOT EXISTS followup (
    receipt INTEGER PRIMARY KEY REFERENCES receipts(id), name TEXT UNIQUE NOT NULL,
    observed INTEGER NOT NULL, failure INTEGER NOT NULL CHECK(failure BETWEEN 0 AND 1)
);
CREATE INDEX IF NOT EXISTS followup_times ON followup(observed);
'''


class ReceiptStore:
    def __init__(self, source):
        self.file = Path(source)
        self.file.parent.mkdir(exist_ok=True,parents=True)
        with self.cursor() as database:
            database.execute('PRAGMA journal_mode=WAL')
            database.executescript(SETUP)

    @contextmanager
    def cursor(self, update=False):
        db = sqlite3.connect(self.file, timeout=6)
        try:
            db.execute('PRAGMA foreign_keys=ON')
            with db:
                if update:
                    db.execute('BEGIN IMMEDIATE')
                yield db
        finally:
            db.close()


def prior(database, release, nonce):
    sql = 'SELECT id,observed_at,lane,integrity,content FROM receipts WHERE release_clock=? AND nonce=?'
    return database.execute(sql,(release,nonce)).fetchone()


def read_previous(old, candidate):
    if old is None:
        return None
    if old[3] != candidate.request_hash:
        raise Conflict('REUSED_REQUEST_ID')
    return json.loads(old[4])


class Receipts:
    def __init__(self, path):
        self.storage = ReceiptStore(path)

    def replay(self, expected):
        with self.storage.cursor() as database:
            existing = prior(database,expected.epoch,expected.request_id)
        return read_previous(existing,expected)

    def save(self, token, route, result):
        sealed = dict(result, run=token.request_id, epoch=token.epoch, version=token.version)
        with self.storage.cursor(update=True) as database:
            sql = '''INSERT INTO receipts(release_clock,nonce,observed_at,lane,integrity,content)
                     VALUES (?,?,?,?,?,?) ON CONFLICT(release_clock, nonce) DO NOTHING'''
            state = (token.epoch,token.request_id,token.at,route,token.request_hash,encoded(sealed))
            written = database.execute(sql,state).rowcount
            if not written:
                return read_previous(prior(database,token.epoch,token.request_id), token)
        return sealed

    def record_outcome(self, payload):
        observation = Exposure.parse(payload)
        with self.storage.cursor(update=True) as database:
            data = prior(database,observation.epoch,observation.run)
            if data is None:
                raise Missing('EXPOSURE_NOT_FOUND')
            identity, produced, lane, _, _ = data
            if produced > observation.at:
                raise ContractError('OUTCOME_PRECEDES_REQUEST')
            required = (identity,observation.event,observation.at,int(observation.failed))
            inserted = database.execute('INSERT OR IGNORE INTO followup VALUES (?,?,?,?)',required).rowcount
            if not inserted:
                former = database.execute('SELECT * FROM followup WHERE receipt=?',(identity,)).fetchone()
                if required != former:
                    raise Conflict('OUTCOME_ALREADY_RECORDED')
        return {'event':observation.event,'route':lane,'duplicate':not inserted}

    def observations(self, release, begin, end):
        query = '''SELECT r.lane, COUNT(f.receipt), SUM(f.failure) FROM followup f JOIN receipts r ON r.id=f.receipt
                   WHERE r.release_clock=? AND f.observed>=? AND f.observed<? GROUP BY r.lane'''
        with self.storage.cursor() as database:
            found = database.execute(query,(release,begin,end)).fetchall()
        return {key:dict(total=size,failed=bad) for key,size,bad in found}

    def feedback_events(self, release, begin, end):
        """窗内反馈明细：回执决定内容（含归属与引文）与结果标记的联表。"""
        query = '''SELECT r.nonce AS run, r.observed_at AS requested_at, r.lane AS lane,
                          r.content AS content, f.observed AS feedback_at,
                          f.failure AS failed, f.name AS event
                   FROM followup f JOIN receipts r ON r.id = f.receipt
                   WHERE r.release_clock=? AND f.observed>=? AND f.observed<?
                   ORDER BY f.observed, f.receipt'''
        with self.storage.cursor() as database:
            rows = database.execute(query, (release, begin, end)).fetchall()
        events = []
        for run, requested_at, lane, content, feedback_at, failed, event in rows:
            try:
                payload = json.loads(content) if isinstance(content, str) else (content or {})
            except (ValueError, TypeError):
                payload = {}
            events.append(dict(run=run, requested_at=requested_at, lane=lane, content=payload,
                               feedback_at=feedback_at, failed=bool(failed), event=event))
        return events

    def summary(self, release):
        with self.storage.cursor() as database:
            lanes = dict(database.execute('SELECT lane,count(*) FROM receipts WHERE release_clock=? GROUP BY lane',(release,)))
            clauses = '''SELECT j.key, sum(j.value) FROM receipts r, json_each(r.content,'$.filtered') j
                         WHERE release_clock=? GROUP BY j.key'''
            blocked = dict(database.execute(clauses,(release,)))
            return dict(requests=sum(lanes.values()),filtered=blocked,routes=lanes)

    def recall_decision(self, era, token):
        with self.storage.cursor() as database:
            info = prior(database,era,token)
            if info is None:
                raise Missing('RUN_NOT_FOUND')
            _, seen, label, _, payload = info
            return {'run':token,'epoch':era,'at':seen,'route':label,'response':json.loads(payload)}

    def timeline(self, era, after, size):
        with self.storage.cursor() as database:
            sql = 'SELECT nonce,observed_at,lane FROM receipts WHERE release_clock=? AND observed_at>=? ORDER BY observed_at,nonce LIMIT ?'
            return [dict(run=key,at=stamp,route=channel) for key,stamp,channel in database.execute(sql,(era,after,size))]
