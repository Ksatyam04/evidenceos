import { useCallback, useEffect, useState } from 'react';

type Status = 'checking' | 'ready' | 'unavailable' | 'offline';

const messages: Record<Status, { title: string; detail: string }> = {
  checking: { title: 'Checking connection', detail: 'Waiting for the local readiness check.' },
  ready: { title: 'Local prerequisites ready', detail: 'FastAPI and the configured PostgreSQL runtime connection responded.' },
  unavailable: { title: 'Database unavailable', detail: 'The API responded, but its PostgreSQL readiness check failed.' },
  offline: { title: 'API unavailable', detail: 'Check your browser connection and make sure the local API is running.' },
};

async function readStatus(signal: AbortSignal): Promise<Status> {
  try {
    const response = await fetch('/health/ready', { signal, cache: 'no-store' });
    if (response.status !== 200 && response.status !== 503) return 'offline';
    const body = await response.json();
    if (response.ok && body?.status === 'ok') return 'ready';
    if (response.status === 503 && body?.code === 'database_unavailable') return 'unavailable';
  } catch {
    // Disconnected, timed out, or an invalid response from the local proxy.
  }
  return 'offline';
}

export function useConnection() {
  const [status, setStatus] = useState<Status>('checking');
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let current = true;
    const timer = window.setTimeout(() => controller.abort(), 10_000);
    void readStatus(controller.signal).then((result) => {
      window.clearTimeout(timer);
      if (current) setStatus(result);
    });
    return () => {
      current = false;
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [attempt]);

  const refresh = useCallback(() => {
    setStatus('checking');
    setAttempt((value) => value + 1);
  }, []);

  useEffect(() => {
    window.addEventListener('offline', refresh);
    window.addEventListener('online', refresh);
    return () => {
      window.removeEventListener('offline', refresh);
      window.removeEventListener('online', refresh);
    };
  }, [refresh]);

  return { status, message: messages[status], refresh };
}

export function Connection({ connection }: { connection: ReturnType<typeof useConnection> }) {
  const { status, message, refresh } = connection;
  return (
    <>
      <p className="intro">Check the connection before running the synthetic fixture workflow.</p>
      <section className="panel" aria-labelledby="connection-heading">
        <h2 id="connection-heading">Service connection</h2>
        <p>{message.detail}</p>
        <button type="button" onClick={() => { if (status !== 'checking') refresh(); }}
          aria-disabled={status === 'checking'}>Check connection</button>
      </section>
      <section className="panel" aria-labelledby="fixture-heading">
        <h2 id="fixture-heading">Fixture verification</h2>
        <p>Run the synthetic fixture checks from the project terminal.</p>
        <pre><code>python -m scripts.project smoke</code></pre>
      </section>
    </>
  );
}
