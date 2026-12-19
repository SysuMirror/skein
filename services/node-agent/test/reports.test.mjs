import assert from 'node:assert/strict';
import test from 'node:test';

import { extractReports, normalizeReport } from '../worker-reports.mjs';

test('extracts a valid report marker line and normalizes fields', () => {
  const text = [
    'Working on the ticket.',
    'SKEIN_REPORT: {"kind":"proposal","severity":"warning","summary":"Frontend change conflicts with scope","proposal":{"summary":"Change backend only and report frontend gap"},"needs_decision":true}',
    'Continuing the original plan.',
  ].join('\n');
  const reports = extractReports(text);
  assert.equal(reports.length, 1);
  assert.equal(reports[0].kind, 'proposal');
  assert.equal(reports[0].needs_decision, true);
  assert.equal(reports[0].proposal.summary, 'Change backend only and report frontend gap');
});

test('ignores malformed markers and normalizes unknown kinds/severities', () => {
  const malformed = extractReports('SKEIN_REPORT: not-json');
  assert.deepEqual(malformed, []);
  const report = normalizeReport({
    kind: 'weird',
    severity: 'fatal',
    summary: '  scope conflict  ',
    proposal: 'ask manager',
  });
  assert.equal(report.kind, 'concern');
  assert.equal(report.severity, 'warning');
  assert.equal(report.summary, 'scope conflict');
  assert.equal(report.proposal.summary, 'ask manager');
  assert.equal(normalizeReport({ summary: '' }), null);
});


test('promotes needs_decision nested inside proposal and strips it from proposal', () => {
  const report = normalizeReport({
    kind: 'proposal',
    summary: 'Scope conflict',
    proposal: { summary: 'extend scope', needs_decision: true },
  });
  assert.equal(report.needs_decision, true);
  assert.equal(report.proposal.needs_decision, undefined);
});


test('accepts JSON-string proposals, top-level structured fields and acceptance gaps', () => {
  const fromString = normalizeReport({
    kind: 'proposal',
    summary: 'Need scope change',
    proposal: '{"summary":"extend","scope":{"allow":["backend/**"]},"needs_decision":true}',
  });
  assert.equal(fromString.needs_decision, true);
  assert.deepEqual(fromString.proposal.scope, { allow: ['backend/**'] });

  const topLevel = normalizeReport({
    kind: 'handoff',
    summary: 'Partial completion',
    scope: { allow: ['backend/**'] },
    acceptance_gaps: ['frontend button — blocked by scope'],
  });
  assert.equal(topLevel.needs_decision, true);
  assert.deepEqual(topLevel.proposal.scope, { allow: ['backend/**'] });
  assert.deepEqual(topLevel.proposal.acceptance_gaps, ['frontend button — blocked by scope']);
  assert.equal(topLevel.severity, 'warning');
});
