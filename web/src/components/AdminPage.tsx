"use client";

import { useState } from "react";

type ReviewItem = {
  id: number;
  kind: string;
  reason: string;
  payload: Record<string, unknown>;
  created_at: string;
  source_id: string | null;
  source_title: string | null;
};

type AdminStatus = {
  status: string;
  source_ids?: string[];
  run_id?: string | null;
  created_at?: string | null;
  published_at?: string | null;
  notes?: string | null;
};

type OperationsMetrics = {
  days_since_publish: number | null;
  latest_pipeline_status: string;
  unresolved_review_items: number;
  approval_records: number;
  searches: number;
  no_match_rate: number;
  fallbacks: number;
  validator_failures: number;
  estimated_llm_cost_usd: number | null;
  available: boolean;
};

async function adminRequest<T>(path: string, key: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api/backend/admin${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      "X-API-Key": key,
      ...init?.headers,
    },
    cache: "no-store",
  });
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const detail =
      typeof body === "object" && body !== null && "detail" in body &&
      typeof body.detail === "string"
        ? body.detail
        : `Admin request failed (${response.status})`;
    throw new Error(detail);
  }
  return body as T;
}

export function AdminPage() {
  const [key, setKey] = useState("");
  const [items, setItems] = useState<ReviewItem[]>([]);
  const [ingestion, setIngestion] = useState<AdminStatus | null>(null);
  const [metrics, setMetrics] = useState<OperationsMetrics | null>(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  async function loadReviewQueue() {
    setBusy(true);
    setMessage("");
    try {
      const response = await adminRequest<{ items: ReviewItem[] }>("/review", key);
      setItems(response.items);
      const status = await adminRequest<AdminStatus>("/ingest", key);
      setIngestion(status);
      setMetrics(await adminRequest<OperationsMetrics>("/metrics", key));
    } catch (cause) {
      setMessage(cause instanceof Error ? cause.message : "Could not load admin data.");
    } finally {
      setBusy(false);
    }
  }

  async function startIngestion() {
    setBusy(true);
    setMessage("");
    try {
      const response = await adminRequest<AdminStatus>("/ingest", key, {
        method: "POST",
        body: JSON.stringify({ source_ids: [] }),
      });
      setIngestion(response);
      setMessage("Ingestion was queued. Refresh shortly to check its status.");
    } catch (cause) {
      setMessage(cause instanceof Error ? cause.message : "Could not start ingestion.");
    } finally {
      setBusy(false);
    }
  }

  async function resolveItem(item: ReviewItem) {
    setBusy(true);
    setMessage("");
    try {
      await adminRequest(`/review/${item.id}`, key, {
        method: "POST",
        body: JSON.stringify({ resolved: true }),
      });
      setItems((current) => current.filter(({ id }) => id !== item.id));
    } catch (cause) {
      setMessage(cause instanceof Error ? cause.message : "Could not update review item.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="page-wrap page-stack">
      <section className="page-intro">
        <div className="eyebrow">OPERATIONS</div>
        <h1>Admin review</h1>
        <p>Manage queued data-quality reviews and start a configured ingestion run.</p>
      </section>

      <section className="panel admin-panel">
        <label htmlFor="admin-key">Admin API key</label>
        <input
          autoComplete="off"
          id="admin-key"
          onChange={(event) => setKey(event.target.value)}
          type="password"
          value={key}
        />
        <p className="small-text muted">The key is kept only in this page’s memory.</p>
        <div className="admin-actions">
          <button
            className="button button-outline"
            disabled={busy || !key}
            onClick={() => void loadReviewQueue()}
            type="button"
          >
            Load admin data
          </button>
          <button
            className="button button-primary"
            disabled={busy || !key}
            onClick={() => void startIngestion()}
            type="button"
          >
            Start ingestion
          </button>
        </div>
        {message && <p aria-live="polite" role="status">{message}</p>}
      </section>

      {ingestion && (
        <section className="panel" aria-labelledby="ingestion-heading">
          <h2 id="ingestion-heading">Latest ingestion</h2>
          <p>Status: <strong>{ingestion.status}</strong></p>
          {ingestion.run_id && <p>Run: <code>{ingestion.run_id}</code></p>}
          {ingestion.published_at && <p>Published: {ingestion.published_at}</p>}
          {ingestion.notes && <p>{ingestion.notes}</p>}
        </section>
      )}

      {metrics && (
        <section className="panel" aria-labelledby="metrics-heading">
          <h2 id="metrics-heading">Operational metrics (30 days)</h2>
          {!metrics.available && (
            <p className="muted">Redis is not configured; counters are unavailable.</p>
          )}
          <dl className="admin-metrics">
            <div>
              <dt>Last publish age</dt>
              <dd>{metrics.days_since_publish === null ? "Not published" : `${metrics.days_since_publish} days`}</dd>
            </div>
            <div><dt>Pipeline status</dt><dd>{metrics.latest_pipeline_status}</dd></div>
            <div><dt>Unresolved reviews</dt><dd>{metrics.unresolved_review_items}</dd></div>
            <div><dt>Approval records</dt><dd>{metrics.approval_records}</dd></div>
            <div><dt>Searches</dt><dd>{metrics.searches}</dd></div>
            <div><dt>No-match rate</dt><dd>{(metrics.no_match_rate * 100).toFixed(1)}%</dd></div>
            <div><dt>Answer fallbacks</dt><dd>{metrics.fallbacks}</dd></div>
            <div><dt>Validator failures</dt><dd>{metrics.validator_failures}</dd></div>
            <div>
              <dt>Estimated LLM cost</dt>
              <dd>
                {metrics.estimated_llm_cost_usd === null
                  ? "Configure Groq token rates"
                  : `$${metrics.estimated_llm_cost_usd.toFixed(4)}`}
              </dd>
            </div>
          </dl>
        </section>
      )}

      <section className="panel" aria-labelledby="review-heading">
        <h2 id="review-heading">Unresolved review queue ({items.length})</h2>
        {items.length === 0 ? (
          <p className="muted">Load admin data to view pending review items.</p>
        ) : (
          <ul className="admin-review-list">
            {items.map((item) => (
              <li key={item.id}>
                <div>
                  <strong>{item.kind}: {item.reason}</strong>
                  <p className="small-text muted">
                    {item.source_title ?? item.source_id ?? "Source not recorded"} · {new Date(item.created_at).toLocaleString()}
                  </p>
                  <pre>{JSON.stringify(item.payload, null, 2)}</pre>
                </div>
                <button
                  className="button button-outline button-small"
                  disabled={busy}
                  onClick={() => void resolveItem(item)}
                  type="button"
                >
                  Mark reviewed
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>
    </main>
  );
}
