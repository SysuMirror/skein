// The worker gets an explicit allowlist, not the node's whole environment.
// Model-gateway variables are allowed; control-plane and node credentials are not.
// Strict mode keeps reading, editing and git, and lets only VERIFY_COMMAND run tests:
// a worker cannot start the whole suite, an install, or an arbitrary script.
const STRICT_TOOLS = [
  'Read', 'Glob', 'Grep', 'Edit', 'Write',
  'Bash(git:*)', 'Bash(ls:*)', 'Bash(cat:*)', 'Bash(head:*)', 'Bash(tail:*)', 'Bash(grep:*)',
  'Bash(find:*)', 'Bash(wc:*)', 'Bash(diff:*)', 'Bash(pwd)', 'Bash(echo:*)',
];

export function verificationToolPatterns(command) {
  return String(command || '')
    .split(/&&|;|\|\|/)
    .map((part) => part.trim())
    .filter((part) => part && !/[|<>]/.test(part))
    .map((part) => `Bash(${part}:*)`);
}

export function workerTools({
  allowed,
  verifyCommand = '',
  strict = false,
  verifyInvocation = '',
}) {
  if (allowed) return allowed;
  const base = strict
    ? STRICT_TOOLS
    : [
        'Read', 'Glob', 'Grep', 'Edit', 'Write',
        'Bash(git:*)', 'Bash(ls:*)', 'Bash(cat:*)', 'Bash(head:*)', 'Bash(tail:*)',
        'Bash(grep:*)', 'Bash(find:*)', 'Bash(wc:*)', 'Bash(diff:*)', 'Bash(pwd)',
        'Bash(echo:*)', 'Bash(node --check:*)', 'Bash(npm test:*)', 'Bash(npm run test:*)',
        'Bash(npx vitest:*)', 'Bash(python3 -m pytest:*)',
      ];
  // An allowed pattern is a prefix match, so a raw command can be extended by appending
  // to it. A wrapper invocation is the only strict form that cannot be.
  const verify = verifyInvocation
    ? [`Bash(${verifyInvocation}:*)`]
    : strict
      ? []
      : verificationToolPatterns(verifyCommand);
  return [...base, ...verify].join(',');
}

const ALLOWED = new Set([
  'PATH', 'HOME', 'LANG', 'LC_ALL', 'TMPDIR', 'TERM',
  'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY',
  'http_proxy', 'https_proxy', 'no_proxy',
  'SSL_CERT_FILE', 'SSL_CERT_DIR', 'NODE_EXTRA_CA_CERTS',
  'GIT_SSH_COMMAND', 'GIT_AUTHOR_NAME', 'GIT_AUTHOR_EMAIL',
  'GIT_COMMITTER_NAME', 'GIT_COMMITTER_EMAIL',
  'WORKER_MODEL_BASE', 'WORKER_MODEL_KEY', 'WORKER_MODEL',
  'ANTHROPIC_BASE_URL', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_API_KEY',
  'ANTHROPIC_MODEL', 'ANTHROPIC_SMALL_FAST_MODEL',
  'OPENAI_BASE_URL', 'OPENAI_API_KEY', 'OPENAI_MODEL',
  'IS_SANDBOX', 'POD_NAME',
]);

export function workerEnvironment(base) {
  const out = {};
  for (const key of ALLOWED) {
    if (base[key] !== undefined) out[key] = base[key];
  }
  return out;
}

// Effective per-ticket execution settings. A ticket may override the verification
// command and tighten timeouts or the tool policy, but the node's configured values are
// ceilings: a requested timeout is clamped down to them and the node's strict switch can
// never be loosened.
export function resolveExecution(
  raw,
  { verifyCommand = '', taskTimeoutMs = 0, verifyTimeoutMs = 0, strictTools = false } = {},
) {
  const data = raw && typeof raw === 'object' && !Array.isArray(raw) ? raw : {};
  const command =
    typeof data.verify_command === 'string' && data.verify_command.trim()
      ? data.verify_command.trim()
      : String(verifyCommand || '');
  const pick = (value, ceiling) => {
    const number = Number(value);
    const cap = Number(ceiling) > 0 ? Math.floor(Number(ceiling)) : 0;
    if (!Number.isFinite(number) || number <= 0) return cap;
    return cap > 0 ? Math.min(cap, Math.floor(number)) : Math.floor(number);
  };
  const budget = Number(data.token_budget);
  return {
    verify_command: command,
    task_timeout_ms: pick(data.task_timeout_ms, taskTimeoutMs),
    verify_timeout_ms: pick(data.verify_timeout_ms, verifyTimeoutMs),
    token_budget: Number.isFinite(budget) && budget > 0 ? Math.floor(budget) : 0,
    strict_tools: Boolean(strictTools) || data.strict_tools === true,
  };
}

// Model tokens a gateway-reported usage object accounts for (input, output and the
// prompt-cache counts). A missing or malformed usage object is zero, never an error.
export function usageTokens(usage) {
  if (!usage || typeof usage !== 'object') return 0;
  let total = 0;
  for (const key of [
    'input_tokens',
    'output_tokens',
    'cache_creation_input_tokens',
    'cache_read_input_tokens',
  ]) {
    const value = Number(usage[key]);
    if (Number.isFinite(value) && value > 0) total += value;
  }
  return total;
}

// Windows tools resolve the profile directory from USERPROFILE, not HOME; without it the
// agent falls back to the node user's real profile and its credentials, not the worker HOME.
export function workerProcessEnvironment(base, home, platform = process.platform) {
  const out = workerEnvironment(base);
  out.HOME = home;
  if (platform === 'win32') out.USERPROFILE = home;
  // A worker commits; without an identity a model invents one or the commit fails.
  for (const [key, value] of [
    ['GIT_AUTHOR_NAME', 'Skein Worker'],
    ['GIT_AUTHOR_EMAIL', 'skein-worker@localhost'],
    ['GIT_COMMITTER_NAME', 'Skein Worker'],
    ['GIT_COMMITTER_EMAIL', 'skein-worker@localhost'],
  ]) {
    if (out[key] === undefined) out[key] = value;
  }
  return out;
}
