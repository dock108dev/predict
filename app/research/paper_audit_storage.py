"""Bounded immutable audit records with exact ordered evidence reconstruction."""

from hashlib import sha256
import json

from psycopg.types.json import Jsonb

from app.storage.store import encoded

VERSION = 'paper-decision-evidence-1'
INLINE_BYTES = 8192
PART_BYTES = 8192
MAX_PARTS = 1024
MAX_BYTES = PART_BYTES * MAX_PARTS


class AuditCapacityExceeded(ValueError):
    pass


def prepare(decision):
    raw = encoded(decision)
    if len(raw) > MAX_BYTES:
        raise AuditCapacityExceeded('decision_audit_capacity_exceeded')
    if len(raw) <= INLINE_BYTES:
        return decision, ()
    parts = tuple(raw[offset:offset+PART_BYTES] for offset in range(0, len(raw), PART_BYTES))
    manifest = dict(version=decision['version'], variant=decision['variant'], market=decision['market'],
                    audit_storage=dict(version=VERSION, sha256=sha256(raw).hexdigest(),
                                       bytes=len(raw), parts=len(parts)))
    if len(encoded(manifest)) > INLINE_BYTES:
        raise AuditCapacityExceeded('decision_audit_manifest_capacity_exceeded')
    return manifest, parts


def store(db, row, ticket_id, decided_at, decision):
    from . import experiment

    manifest, parts = prepare(decision)
    experiment._storage_runway(db, len(encoded(manifest))+sum(map(len,parts))+len(parts)*1024)
    with db.transaction():
        inserted = db.execute('''INSERT INTO public.paper_price_audit_decision
            (campaign_id,ticket_id,game_id,schedule_id,target_at,decided_at,payload)
            VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING ticket_id''',
            (row['campaign_id'],ticket_id,row['game_id'],row['schedule_id'],row['target_at'],
             decided_at,Jsonb(manifest))).fetchone()
        if inserted and parts:
            with db.cursor() as cursor:
                cursor.executemany('''INSERT INTO public.paper_price_audit_evidence
                    (campaign_id,ticket_id,part,sha256,body) VALUES (%s,%s,%s,%s,%s)''',
                    [(row['campaign_id'],ticket_id,index,sha256(body).hexdigest(),body)
                     for index,body in enumerate(parts)])


def restore(manifest, parts):
    if 'audit_storage' not in manifest:
        return manifest
    spec = manifest['audit_storage']
    if (not isinstance(spec,dict) or spec.get('version') != VERSION or type(spec.get('parts')) is not int
            or not 1 <= spec['parts'] <= MAX_PARTS or type(spec.get('bytes')) is not int
            or not INLINE_BYTES < spec['bytes'] <= MAX_BYTES or len(parts) != spec['parts']):
        raise ValueError('decision_audit_evidence_manifest_invalid')
    bodies = []
    for index, part in enumerate(parts):
        body = bytes(part['body'])
        if (part['part'] != index or not 1 <= len(body) <= PART_BYTES
                or sha256(body).hexdigest() != part['sha256']):
            raise ValueError('decision_audit_evidence_part_invalid')
        bodies.append(body)
    raw = b''.join(bodies)
    if len(raw) != spec['bytes'] or sha256(raw).hexdigest() != spec['sha256']:
        raise ValueError('decision_audit_evidence_digest_mismatch')
    decision = json.loads(raw)
    if (not isinstance(decision, dict) or encoded(decision) != raw
            or any(decision.get(key) != manifest.get(key) for key in ('version','variant','market'))):
        raise ValueError('decision_audit_evidence_identity_mismatch')
    return decision


def hydrate(db, row):
    manifest = row['payload']
    if 'audit_storage' not in manifest:
        return row
    parts = db.execute('''SELECT part,sha256,body FROM public.paper_price_audit_evidence
        WHERE (campaign_id,ticket_id)=(%s,%s) ORDER BY part LIMIT 1025''',
        (row['campaign_id'],row['ticket_id'])).fetchall()
    return dict(row, payload=restore(manifest, parts))
