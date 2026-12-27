"use client";

import { useEffect, useMemo, useState } from "react";

import { apiGet, formatDate } from "@/lib/api";
import type { SourceDocument } from "@/lib/types";

type SourcesResponse = { sources: SourceDocument[]; total: number; data_as_of: string | null };

const statusLabel: Record<string, string> = {
  processed: "Indexed",
  pending: "Pending",
  failed: "Needs review",
};

export function SourcesPage() {
  const [sources, setSources] = useState<SourceDocument[]>([]);
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("all");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    apiGet<SourcesResponse>("/api/sources")
      .then((response) => {
        if (active) setSources(response.sources);
      })
      .catch((cause: unknown) => {
        if (active) setError(cause instanceof Error ? cause.message : "Could not load sources.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return sources.filter((source) => {
      const matchesText =
        !needle ||
        [source.source_id, source.title, source.period_start, source.period_end]
          .some((value) => value?.toLowerCase().includes(needle));
      return matchesText && (status === "all" || source.status === status);
    });
  }, [query, sources, status]);

  return (
    <main className="page-wrap page-stack">
      <div className="page-intro">
        <div className="eyebrow">DATA PROVENANCE</div>
        <h1>CDSCO source documents</h1>
        <p>Browse the official regulatory documents indexed by OMII and see when each was fetched.</p>
      </div>
      <div className="info-banner">
        Search results and counts depend on the CDSCO documents loaded into this dataset. Unpublished
        or not-yet-ingested records will not appear.
      </div>
      <section className="panel source-toolbar">
        <label className="source-search">
          Search documents
          <input
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search title, source, or covered period"
            type="search"
            value={query}
          />
        </label>
        <label>
          Status
          <select onChange={(event) => setStatus(event.target.value)} value={status}>
            <option value="all">All statuses</option>
            <option value="processed">Indexed</option>
            <option value="pending">Pending</option>
            <option value="failed">Needs review</option>
          </select>
        </label>
      </section>
      {loading && <div className="panel loading-panel"><span className="spinner" />Loading source registry…</div>}
      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {!loading && !error && (
        <section className="panel table-panel">
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">Source document</th>
                  <th scope="col">Covered period</th>
                  <th scope="col">Fetched</th>
                  <th scope="col">Status</th>
                  <th scope="col">Records</th>
                  <th scope="col">Source link</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((source) => (
                  <tr key={source.id}>
                    <th scope="row">
                      <strong>{source.title || source.source_id}</strong>
                      <span className="table-subtitle">{source.source_id}</span>
                    </th>
                    <td>{source.period_start || source.period_end
                      ? `${source.period_start || "Start not stated"} – ${source.period_end || "Current"}`
                      : "Not stated"}</td>
                    <td>{formatDate(source.fetched_at)}</td>
                    <td><span className={`badge ${source.status === "processed" ? "badge-green" : "badge-neutral"}`}>{statusLabel[source.status] || source.status}</span></td>
                    <td>{source.records} total · {source.oncology_records} oncology</td>
                    <td><a href={source.url} rel="noreferrer" target="_blank">Open source ↗</a></td>
                  </tr>
                ))}
                {filtered.length === 0 && (
                  <tr><td className="table-empty" colSpan={6}>No source documents match these filters.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </main>
  );
}
