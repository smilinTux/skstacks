// skstats admin bootstrap: replace Umami's seeded `admin` / `umami` login with
// the vault's skstats.ADMIN_PASSWORD, through Umami's own API.
//
// Run by tasks/admin_bootstrap.yml in a throwaway container of the Umami image
// itself (Node 22, global fetch) on the stack's overlay network. Input is ONE
// JSON object on stdin, so no secret is ever on a command line:
//
//   {"url": "http://skstats-prod_umami:3000", "username": "admin",
//    "default_password": "umami", "password": "<vault ADMIN_PASSWORD>",
//    "wait_seconds": 300}
//
// Output is ONE JSON line on stdout, status only, never a secret:
//
//   {"status": "changed"}          the seeded password was live and is now the vault's
//   {"status": "already-set"}      the seeded password is gone and the vault's works
//   {"status": "changed-elsewhere"} the seeded password is gone, the vault's does not
//                                  work either (someone changed it in the UI): fine,
//                                  the point is that admin/umami no longer logs in
//
// Any other outcome (Umami never answers, the change is refused, the seeded
// password still works afterwards) exits non-zero, and the play stops with
// the dashboard still unpublished.

const readStdin = async () => {
  const chunks = [];
  for await (const chunk of process.stdin) chunks.push(chunk);
  return Buffer.concat(chunks).toString('utf8');
};

const fail = (message) => {
  process.stdout.write(JSON.stringify({ status: 'error', message }) + '\n');
  process.exit(1);
};

const input = JSON.parse(await readStdin());
const base = String(input.url || '').replace(/\/+$/, '');
const username = input.username || 'admin';
const seeded = input.default_password || 'umami';
const wanted = String(input.password || '');
const waitSeconds = Number(input.wait_seconds || 300);

if (!base) fail('no url');
if (wanted.length < 12 || wanted === seeded) fail('the vault password is missing, too short or the seeded one');

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// Umami migrates the database on start; wait until it answers its heartbeat.
const deadline = Date.now() + waitSeconds * 1000;
for (;;) {
  try {
    const r = await fetch(`${base}/api/heartbeat`, { signal: AbortSignal.timeout(5000) });
    if (r.ok) break;
  } catch {
    // not up yet
  }
  if (Date.now() > deadline) fail(`Umami did not answer ${base}/api/heartbeat within ${waitSeconds}s`);
  await sleep(3000);
}

const login = async (password) => {
  const r = await fetch(`${base}/api/auth/login`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ username, password }),
    signal: AbortSignal.timeout(15000),
  });
  let body = null;
  try {
    body = await r.json();
  } catch {
    // an empty or non-JSON body is reported by status only
  }
  return { status: r.status, body };
};

const first = await login(seeded);

if (first.status === 401) {
  const mine = await login(wanted);
  const status = mine.status === 200 ? 'already-set' : 'changed-elsewhere';
  process.stdout.write(JSON.stringify({ status }) + '\n');
  process.exit(0);
}

if (first.status !== 200 || !first.body || !first.body.token) {
  fail(`unexpected answer to the seeded login: HTTP ${first.status}`);
}

const change = await fetch(`${base}/api/me/password`, {
  method: 'POST',
  headers: {
    'content-type': 'application/json',
    authorization: `Bearer ${first.body.token}`,
  },
  body: JSON.stringify({ currentPassword: seeded, newPassword: wanted }),
  signal: AbortSignal.timeout(15000),
});
if (!change.ok) fail(`Umami refused the password change: HTTP ${change.status}`);

const after = await login(seeded);
const mine = await login(wanted);
if (after.status === 200) fail('the seeded password still logs in after the change');
if (mine.status !== 200) fail(`the new password does not log in: HTTP ${mine.status}`);

process.stdout.write(JSON.stringify({ status: 'changed' }) + '\n');
