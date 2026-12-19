// Worker upward feedback protocol: employees report concerns/proposals to their manager.
export const REPORT_PREFIX = 'SKEIN_REPORT:';

export const REPORT_RULES = `7. You are an employee reporting upward: the Router is your manager and the person is the client. If you discover a blocker, a conflict between the ticket and scope/verification rules, a suspected bug outside the ticket, or a concrete plan improvement, emit ONE line in your message:
SKEIN_REPORT: {"kind":"concern|proposal|blocker","severity":"info|warning|critical","summary":"what you found","proposal":{"summary":"the concrete fix or plan change you propose"},"needs_decision":true}
Prepare the concrete resolution in proposal. If you need the ticket's scope, execution (verify_command/timeouts/token_budget) or acceptance criteria changed, put the proposed values directly in proposal as scope, execution and/or acceptance using the same shapes as the ticket. If you could not satisfy an acceptance criterion (for example because scope blocked it), set needs_decision=true and include acceptance_gaps (a list of short "criterion — why" strings) in proposal. Unless you are truly blocked, keep working on the original ticket plan until your manager or the client approves a change; never silently change scope, acceptance or verification.`;

const KINDS = new Set(['concern', 'proposal', 'blocker', 'handoff']);
const SEVERITIES = new Set(['info', 'warning', 'critical']);

export function normalizeReport(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const kind = KINDS.has(String(raw.kind || '').toLowerCase())
    ? String(raw.kind).toLowerCase()
    : 'concern';
  const severity = SEVERITIES.has(String(raw.severity || '').toLowerCase())
    ? String(raw.severity).toLowerCase()
    : 'warning';
  const summary = String(raw.summary || '').trim().slice(0, 1000);
  if (!summary) return null;
  let proposal = {};
  if (raw.proposal && typeof raw.proposal === 'object' && !Array.isArray(raw.proposal)) {
    proposal = { ...raw.proposal };
  } else if (typeof raw.proposal === 'string' && raw.proposal.trim()) {
    let parsed = null;
    try {
      parsed = JSON.parse(raw.proposal);
    } catch {
      parsed = null;
    }
    proposal =
      parsed && typeof parsed === 'object' && !Array.isArray(parsed)
        ? { ...parsed }
        : { summary: raw.proposal.trim().slice(0, 1000) };
  }
  for (const field of ['scope', 'execution', 'acceptance', 'acceptance_gaps']) {
    if (raw[field] !== undefined && proposal[field] === undefined) {
      proposal[field] = raw[field];
    }
  }
  const gaps = Array.isArray(proposal.acceptance_gaps)
    ? proposal.acceptance_gaps.map((item) => String(item || '').trim()).filter(Boolean).slice(0, 20)
    : [];
  if (gaps.length) {
    proposal.acceptance_gaps = Array.from(new Set(gaps));
  } else {
    delete proposal.acceptance_gaps;
  }
  try {
    const text = JSON.stringify(proposal);
    if (text.length > 4000) {
      proposal = { summary: text.slice(0, 3900) };
      if (gaps.length) proposal.acceptance_gaps = Array.from(new Set(gaps));
    }
  } catch {
    proposal = {};
  }
  const nestedDecision = proposal.needs_decision === true;
  if ('needs_decision' in proposal) delete proposal.needs_decision;
  return {
    kind,
    severity: gaps.length && severity === 'info' ? 'warning' : severity,
    summary,
    proposal,
    needs_decision: raw.needs_decision === true || nestedDecision || gaps.length > 0,
  };
}

export function extractReports(text) {
  const reports = [];
  for (const line of String(text || '').split(/\r?\n/)) {
    const index = line.indexOf(REPORT_PREFIX);
    if (index < 0) continue;
    const raw = line.slice(index + REPORT_PREFIX.length).trim().replace(/^`+|`+$/g, '');
    try {
      const parsed = JSON.parse(raw);
      const report = normalizeReport(parsed);
      if (report) reports.push(report);
    } catch {
      // A malformed report marker is ignored; the worker's normal output still stands.
    }
  }
  return reports;
}
