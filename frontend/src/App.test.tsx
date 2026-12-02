import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { App } from './App';

const ready = { status: 'ok' };

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('local connection panel', () => {
  it('shows pending status then displays the actual response', async () => {
    const request = vi.fn().mockResolvedValue(Response.json(ready));
    vi.stubGlobal('fetch', request);
    render(<App />);

    expect(screen.getByRole('status').textContent).toContain('Checking connection');
    expect(screen.getByRole<HTMLButtonElement>('button').disabled).toBe(true);
    await screen.findByText('Local prerequisites ready');
    expect(screen.getByRole<HTMLButtonElement>('button').disabled).toBe(false);
    expect(request).toHaveBeenCalledWith('/health/ready', expect.objectContaining({ cache: 'no-store' }));
  });

  it('shows the database failure and recovers after retry', async () => {
    const request = vi.fn()
      .mockResolvedValueOnce(Response.json({ code: 'database_unavailable' }, { status: 503 }))
      .mockResolvedValueOnce(Response.json(ready));
    vi.stubGlobal('fetch', request);
    render(<App />);

    await screen.findByText('Database unavailable');
    fireEvent.click(screen.getByRole('button', { name: 'Check connection' }));
    await screen.findByText('Local prerequisites ready');
    expect(request).toHaveBeenCalledTimes(2);
  });

  it.each([
    () => Promise.reject(new TypeError('Disconnected')),
    () => Promise.resolve(Response.json({ status: 'ready' })),
  ])('treats a disconnected or unexpected API response as unavailable', async (request) => {
    vi.stubGlobal('fetch', request);
    render(<App />);
    await screen.findByText('API unavailable');
  });
});
