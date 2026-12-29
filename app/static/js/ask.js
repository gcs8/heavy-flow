// Talks to sign-in and Admin. Writes carry the token of the session. A session that has ended asks for sign-in and then goes on.

export class Refusal extends Error {
  /** status 0: no answer. fields: path to sentence, for what was typed. */
  constructor(status, message, fields = {}) { super(message); this.status = status; this.fields = fields; }
}

let who = null, again = null;
/** What to do when the session has ended. Without it, the refusal goes to whoever asked. */
export const onEnd = run => { again = run; };

async function once(method, path, body, calm) {
  const headers = { Accept: 'application/json' };
  if (method !== 'GET') { headers['X-CSRF-Token'] = who?.csrf ?? ''; headers['Content-Type'] = 'application/json'; }
  if (calm) headers['X-Background'] = '1';
  let response, text;
  try {
    response = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
    text = await response.text();
  } catch { throw new Refusal(0, 'Heavy Flow did not answer.'); }
  let answer = null;
  try { answer = JSON.parse(text); } catch { /* 204, or something else in between */ }
  if (response.ok && (answer !== null || !text)) return answer;
  throw new Refusal(response.status, answer?.error?.message || answer?.error || `The server answered with error ${response.status}.`, answer?.fields);
}

export async function session(fresh = false) {
  if (!who || fresh) who = await once('GET', '/api/session');
  return who;
}

export async function signOut() {
  await ask('POST', '/api/session/logout').catch(() => {});
  location.assign('/signin');
}

/** For the paths that sign in: a 401 there means a wrong password. */
export async function enter(path, body) {
  await session(true);
  who = await once('POST', `/api/session/${path}`, body);
  return who;
}

/** calm: a question of the page itself. It never puts a dialog on top, and does not keep the session alive. */
export async function ask(method, path, body, calm = false) {
  for (let left = 3; ; left--) {
    if (method !== 'GET') await session();
    const token = who?.csrf;
    try { return await once(method, path, body, calm); } catch (problem) {
      if (problem.status !== 401 || !left) throw problem;
      const now = await session(true);
      // Signed in after all: another tab did that, or the refusal is about something else.
      if (now.role) { if (now.csrf === token) throw problem; } else if (again && !calm) await again(); else throw problem;
    }
  }
}
