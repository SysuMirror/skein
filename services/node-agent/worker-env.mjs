// The worker gets an explicit allowlist, not the node's whole environment.
// Model-gateway variables are allowed; control-plane and node credentials are not.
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
