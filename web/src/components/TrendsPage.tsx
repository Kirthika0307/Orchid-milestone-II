"use client";

import { useEffect, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { apiGet, label } from "@/lib/api";
import type { TrendsResponse } from "@/lib/types";

export function TrendsPage() {
  const [data, setData] = useState<TrendsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    apiGet<TrendsResponse>("/api/trends")
      .then((response) => {
        if (active) setData(response);
      })
      .catch((cause: unknown) => {
        if (active) setError(cause instanceof Error ? cause.message : "Could not load trend aggregates.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const maxCategory = Math.max(1, ...(data?.by_category.map((item) => item.count) ?? []));
  const categories = data?.by_category.map((item) => item.category) ?? [];
  const chartData = (data?.by_year ?? [])
    .filter((item) => item.year !== null)
    .map((year) => ({
      year: year.year,
      label: year.partial ? `${year.year} (to date)` : String(year.year),
      ...Object.fromEntries(
        categories.map((category) => [
          category,
          data?.by_year_category.find(
            (row) => row.year === year.year && row.category === category,
          )?.count ?? 0,
        ]),
      ),
    }));
  const chartColors = ["#0d6e64", "#159b8d", "#f39a4a", "#547c9e", "#8e6e9e", "#8a9b49"];

  return (
    <main className="page-wrap page-stack">
      <div className="page-intro">
        <div className="eyebrow">DATA OVERVIEW</div>
        <h1>CDSCO approval trends</h1>
        <p>Counts from loaded CDSCO approval records only—not clinical recommendations or prescribing guidance.</p>
      </div>
      {loading && <div className="panel loading-panel"><span className="spinner" />Loading trend aggregates…</div>}
      {error && (
        <div className="alert alert-error" role="alert">
          <strong>Unable to load trend aggregates</strong>
          <span>{error}</span>
        </div>
      )}
      {!loading && !error && data && (
        <>
          <section aria-label="Dataset coverage" className="metric-grid">
            <Metric label="Loaded oncology records" value={data.total_records.toLocaleString("en-IN")} />
            <Metric
              label="Dataset date range"
              value={data.coverage.year_min && data.coverage.year_max
                ? `${data.coverage.year_min} – ${data.coverage.year_max}`
                : "Not available"}
              note={data.by_year.some((item) => item.partial) ? "Current year to date" : undefined}
            />
            <Metric label="Indexed source documents" value={data.source_documents.toLocaleString("en-IN")} />
            <Metric label="Categories represented" value={data.by_category.length.toLocaleString("en-IN")} />
          </section>
          {data.total_records === 0 ? (
            <div className="panel empty-state">
              <h2>No trend data available</h2>
              <p>No oncology approval records are currently loaded in the dataset.</p>
            </div>
          ) : (
            <>
              <section className="panel">
                <div className="panel-heading">
                  <div>
                    <h2>Approvals per year</h2>
                    <p className="muted small-text">
                      Counts are based on approval dates and stacked by product category.
                    </p>
                  </div>
                  <span className="badge badge-neutral">n = {data.total_records}</span>
                </div>
                <div className="bar-chart" role="img" aria-label="CDSCO oncology approvals by year and product category">
                  <ResponsiveContainer width="100%" height={280}>
                    <BarChart data={chartData} margin={{ top: 12, right: 12, left: 0, bottom: 4 }}>
                      <CartesianGrid stroke="#d3ddda" strokeDasharray="3 3" vertical={false} />
                      <XAxis dataKey="label" tick={{ fontSize: 11 }} />
                      <YAxis allowDecimals={false} tick={{ fontSize: 11 }} />
                      <Tooltip />
                      <Legend />
                      {categories.map((category, index) => (
                        <Bar
                          dataKey={category}
                          fill={chartColors[index % chartColors.length]}
                          key={category}
                          stackId="approvals"
                        />
                      ))}
                    </BarChart>
                  </ResponsiveContainer>
                </div>
                <p className="muted small-text">
                  Coverage reflects the documents currently ingested. Current-year totals are
                  marked “to date”.
                </p>
              </section>
              <div className="split-grid">
                <section className="panel">
                  <h2>By product category</h2>
                  <div className="rank-list">
                    {data.by_category.map((item) => (
                      <div className="rank-item" key={item.category}>
                        <div className="rank-label">
                          <span>{label(item.category)}</span><strong>{item.count}</strong>
                        </div>
                        <div className="progress-track">
                          <span style={{ width: `${(item.count / maxCategory) * 100}%` }} />
                        </div>
                      </div>
                    ))}
                  </div>
                </section>
                <section className="panel">
                  <h2>Top manufacturers / applicants</h2>
                  {data.top_manufacturers.length > 0 ? (
                    <div
                      className="manufacturer-chart"
                      role="img"
                      aria-label="Top manufacturers by number of oncology approval records"
                    >
                      <ResponsiveContainer width="100%" height={330}>
                        <BarChart
                          data={data.top_manufacturers}
                          layout="vertical"
                          margin={{ top: 4, right: 16, left: 8, bottom: 4 }}
                        >
                          <CartesianGrid stroke="#d3ddda" strokeDasharray="3 3" horizontal={false} />
                          <XAxis allowDecimals={false} type="number" tick={{ fontSize: 11 }} />
                          <YAxis
                            dataKey="manufacturer"
                            type="category"
                            width={140}
                            tick={{ fontSize: 11 }}
                          />
                          <Tooltip />
                          <Bar dataKey="count" fill="#f39a4a" radius={[0, 4, 4, 0]} />
                        </BarChart>
                      </ResponsiveContainer>
                    </div>
                  ) : (
                    <p className="muted">No manufacturer data available.</p>
                  )}
                </section>
              </div>
            </>
          )}
        </>
      )}
    </main>
  );
}

function Metric({ label: title, value, note }: { label: string; value: string; note?: string }) {
  return (
    <article className="panel metric-card">
      <span className="metric-label">{title}</span>
      <strong>{value}</strong>
      {note && <span className="metric-note">{note}</span>}
    </article>
  );
}
