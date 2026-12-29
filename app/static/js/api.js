// Asks the API. An answer, a refusal, a failure and a cancelled question stay four different things.

class Problem extends Error {
  /** kind: "refused" (change the question), "failed" (nobody knows the answer), "unreachable" or "cancelled". */
  constructor(kind, code, message) { super(message); this.kind = kind; this.code = code; }
}

const KEEP_MS = 60e3, KEEP = 40;
const kept = new Map();

function address(path, params) {
  const query = new URLSearchParams();
  for (const [name, value] of Object.entries(params || {})) for (const one of [value].flat()) if (one != null && one !== '') query.append(name, one);
  const text = query.toString();
  return text ? `${path}?${text}` : path;
}

async function get(url, signal, calm, onRetry, retries = 5) {
  let response, body;
  try {
    response = await fetch(url, { signal, headers: { Accept: 'application/json', ...(calm && { 'X-Background': '1' }) } });
    body = await response.text();
  } catch (error) {
    if (signal.aborted) throw new Problem('cancelled', 'cancelled', 'Cancelled.');
    throw new Problem('unreachable', 'unreachable', 'Heavy Flow did not answer. It may be down, or your sign-in has expired.');
  }
  let answer;
  try { answer = JSON.parse(body); } catch { answer = null; }
  if (response.ok && answer) return answer;
  if (response.status === 503 && answer?.code === 'rebuilding_hour' && retries && !signal.aborted) {
    onRetry?.(answer.error);
    await new Promise(done => {
      const timer = setTimeout(done, 2000);
      signal.addEventListener('abort', () => { clearTimeout(timer); done(); }, { once: true });
    });
    if (signal.aborted) throw new Problem('cancelled', 'cancelled', 'Cancelled.');
    return get(url, signal, calm, onRetry, retries - 1);
  }
  // Sign-in of a managed install answers in plain words.
  if (typeof answer?.error === 'string') throw new Problem('unreachable', `http_${response.status}`, response.status === 401 ? 'Your sign-in has ended. Reload the page to sign in again.' : answer.error);
  if (answer?.error) throw new Problem(answer.status === 'refused' ? 'refused' : 'failed', answer.error.code, answer.error.message);
  // A login page or a proxy error instead of the API.
  throw new Problem('unreachable', `http_${response.status}`, response.ok ? 'Something else answered instead of Heavy Flow. Your sign-in may have expired.' : `The server answered with error ${response.status}.`);
}

/** One place on the page that waits for one answer. A new question cancels the one before it. */
export class Line {
  #running = null;

  /** fresh: the page asks again by itself, for news. calm: nobody asked for this. It does not keep a session alive. */
  async ask(path, params, { fresh = false, calm = fresh, onRetry } = {}) {
    this.cancel();
    const url = address(path, params), known = kept.get(url);
    if (known && !fresh && Date.now() - known.at < KEEP_MS) return known.answer;
    const mine = this.#running = new AbortController();
    try {
      const answer = await get(url, mine.signal, calm, onRetry);
      if (mine.signal.aborted) throw new Problem('cancelled', 'cancelled', 'Cancelled.');
      kept.delete(url);
      kept.set(url, { at: Date.now(), answer });
      if (kept.size > KEEP) kept.delete(kept.keys().next().value);
      return answer;
    } finally {
      if (this.#running === mine) this.#running = null;
    }
  }

  cancel() { this.#running?.abort(); this.#running = null; }
}
