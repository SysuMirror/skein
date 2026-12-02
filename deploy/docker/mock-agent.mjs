#!/usr/bin/env node
// A stand-in coding agent for the offline docker compose demo. It speaks the same command
// line and stream-json protocol as the real agent, but never calls a model: it makes a small
// commit on the assigned fix branch so the whole pipeline can be watched end to end.
//
// This is a demo asset, not a replacement for a real agent.
import { execFileSync } from 'node:child_process';
import { appendFileSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { randomBytes } from 'node:crypto';

const args = process.argv.slice(2);
const promptIndex = args.indexOf('-p');
const prompt = promptIndex >= 0 ? String(args[promptIndex + 1] || '') : '';
const resumeIndex = args.indexOf('--resume');
const resumed = resumeIndex >= 0 ? String(args[resumeIndex + 1] || '') : '';
const sessionId = resumed || `mock-${randomBytes(6).toString('hex')}`;

function emit(message) {
  process.stdout.write(JSON.stringify(message) + '\n');
}

function text(value) {
  emit({ type: 'assistant', message: { content: [{ type: 'text', text: value }] } });
}

function git(...argv) {
  return execFileSync('git', argv, { encoding: 'utf8' }).trim();
}

function finish(summary, subtype = 'success') {
  emit({ type: 'result', subtype, result: summary, session_id: sessionId });
  process.exit(subtype === 'success' ? 0 : 1);
}

emit({ type: 'system', subtype: 'init', session_id: sessionId });

const branchMatch =
  prompt.match(/Work branch:\s*([A-Za-z0-9._/-]+)/) ||
  prompt.match(/Stay on branch\s*([A-Za-z0-9._/-]+)/) ||
  prompt.match(/git checkout -b ([A-Za-z0-9._/-]+)/);
const codeMatch = prompt.match(/Ticket\s+([A-Z]{2}-[A-Za-z0-9]+)/);
const branch = branchMatch ? branchMatch[1] : `fix/mock-${Date.now().toString(36)}`;
const branchCode = branch.match(/^fix\/(sk-[a-z0-9]+)$/i);
const code = codeMatch?.[1] || branchCode?.[1].toUpperCase() || 'ticket';

try {
  const current = git('branch', '--show-current');
  if (current !== branch) {
    try {
      git('checkout', '-b', branch);
    } catch {
      git('checkout', branch);
    }
  }
  text(`Working on ${code} on ${branch}.`);
  const source = readFileSync('calculator.py', 'utf8');
  const repaired = source.replace('    return a - b  # FIXME: should be a + b', '    return a + b');
  if (repaired !== source) writeFileSync('calculator.py', repaired);

  const noteDir = 'notes';
  mkdirSync(noteDir, { recursive: true });
  const note = `# ${code}\n\nHandled by the mock agent of the docker compose demo at ${new Date().toISOString()}.\n`;
  appendFileSync(`${noteDir}/${code}.md`, note);
  git('add', 'calculator.py', `${noteDir}/${code}.md`);
  git('-c', 'user.name=Skein mock agent', '-c', 'user.email=mock@example.com', 'commit', '-m', `${code}: note from the demo worker`);
  const commits = git('log', '--oneline', '-1');
  text(`Committed: ${commits}`);
  finish(`Mock fix for ${code} on ${branch}. Committed: ${commits}.`);
} catch (error) {
  finish(`Mock agent could not complete ${code}: ${error.message}`, 'error');
}
