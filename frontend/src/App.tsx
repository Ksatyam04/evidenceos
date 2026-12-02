import { useEffect, useState } from 'react';

type Status = 'checking' | 'ready' | 'unavailable' | 'offline';

const messages: Record<Status, { title: string; detail: string }> = {
  checking: { title: 'Checking connection', detail: 'Waiting for the local readiness check.' },
  ready: { title: 'Local prerequisites ready', detail: 'FastAPI and the configured PostgreSQL runtime connection responded.' },
  unavailable: { title: 'Database unavailable', detail: 'The API responded, but its PostgreSQL readiness check failed.' },
  offline: { title: 'API unavailable', detail: 'Start the local API and check the connection again.' },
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

export function App() {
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

  function refresh() {
    setStatus('checking');
    setAttempt((value) => value + 1);
  }

  const message = messages[status];
  return (
    <>
      <header className="site-header">
        <div className="frame site-header-content">
          <span className="brand">EvidenceOS</span>
          <span className="mode">Synthetic fixture mode</span>
        </div>
      </header>
      <main className="frame">
        <h1>Local foundation</h1>
        <p className="intro">Check the connection before running the synthetic fixture workflow.</p>
        <section className="panel" aria-labelledby="connection-heading">
          <h2 id="connection-heading">Service connection</h2>
          <div className="status" role="status">
            <p className={`status-title ${status}`}>{message.title}</p>
            <p>{message.detail}</p>
          </div>
          <button type="button" onClick={refresh} disabled={status === 'checking'}>Check connection</button>
        </section>
        <section className="panel" aria-labelledby="fixture-heading">
          <h2 id="fixture-heading">Fixture verification</h2>
          <p>Run the fixture checks from the project terminal. The report covers bounded text and membership rules.</p>
          <pre><code>python -m scripts.project smoke</code></pre>
        </section>
      </main>
    </>
  );
}
