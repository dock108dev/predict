"""A ticket exposes missing/corrected result paths independently of venue execution."""
from pathlib import Path
import subprocess


def test_ticket_result_status_and_exact_original_receipt():
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
require('./tests/ev07_dom.cjs');
const strip = text => text.replace(/^import .*;\n/gm, '').replace(/export /g, '');
const context = {document, Date, Intl, URLSearchParams, Set, Map, Number, String, BigInt};
Object.assign(context, vm.runInNewContext('(()=>{' + strip(fs.readFileSync('app/dashboard/opportunity_static/current/workspace-ui.js','utf8')) + ';return {node,pairs,label,link,time};})()', context));
Object.assign(context, vm.runInNewContext('(()=>{' + strip(fs.readFileSync('app/dashboard/opportunity_static/current/support-result.js','utf8')) + ';return {resultCollection};})()', context));
const source = {provider:'sportsgameodds',source_event_id:'exact-event',starts_at:'2026-12-19T23:00:00Z',state:'pending'};
const missing = context.resultCollection({...source,reason:'sporting_result_not_yet_retained'});
assert(missing.textContent.includes('No matching result evidence has been retained.'));
assert(missing.textContent.includes('exact-event'));
assert.equal(missing.querySelectorAll('a').length,0);
const changed = context.resultCollection({...source,state:'excluded',reason:'ticket_frozen_provider_occurrence_does_not_match_current_schedule'});
assert(changed.textContent.includes('provider kickoff changed'));
assert(changed.textContent.includes('recorded kickoff'));
const final = context.resultCollection({...source,reason:'sporting_result_correction_window',result_id:'a'.repeat(64),evidence_url:'/api/research/workspace/result-evidence/'+'a'.repeat(64)});
assert(final.textContent.includes('scheduled correction checks remain'));
assert.equal(final.querySelector('a').href,'/api/research/workspace/result-evidence/'+'a'.repeat(64));
const cancelled = context.resultCollection({...source,reason:'cancelled'});
assert(cancelled.textContent.includes('game was cancelled'));
const exhausted = context.resultCollection({...source,state:'exhausted',reason:'sporting_result_correction_window',result_id:'a'.repeat(64)});
assert(exhausted.textContent.includes('Scheduled result checks finished.'));
assert(!exhausted.textContent.includes('checks remain'));
const providerCancelled = context.resultCollection({...source,reason:'sporting_result_cancelled'});
assert(providerCancelled.textContent.includes('game was cancelled'));
const hostile = context.resultCollection({...source,evidence_url:'https://example.com/receipt'});
assert.equal(hostile.querySelectorAll('a').length,0);
const mismatch = context.resultCollection({...source,result_id:'b'.repeat(64),evidence_url:'/api/research/workspace/result-evidence/'+'a'.repeat(64)});
assert.equal(mismatch.querySelectorAll('a').length,0);
assert.equal(context.resultCollection(null),null);
console.log('PASS exact result source, missing evidence, reschedule, correction and cancellation states');
"""
    result = subprocess.run(['node', '-e', script], cwd=Path(__file__).resolve().parents[1],
                            text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
