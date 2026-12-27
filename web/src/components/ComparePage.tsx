"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { useCompare } from "@/context/CompareContext";
import { apiGet, formatDate, label } from "@/lib/api";
import type { ApprovalRecord } from "@/lib/types";

const rows: { label: string; value: (record: ApprovalRecord) => string }[] = [
  { label: "Active ingredient", value: (record) => record.active_ingredient ?? "Not stated" },
  { label: "Manufacturer / applicant", value: (record) => record.manufacturer ?? "Not stated" },
  { label: "Strength", value: (record) => record.strength ?? "Not stated" },
  { label: "Dosage form", value: (record) => record.dosage_form ?? "Not stated" },
  { label: "Origin", value: (record) => label(record.origin) },
  {
    label: "Record type",
    value: (record) =>
      record.is_originator ? "Originator" : record.is_biosimilar ? "Biosimilar" : "Not stated",
  },
  { label: "Approval date", value: (record) => formatDate(record.approval_date) },
  { label: "Permission number", value: (record) => record.permission_number ?? "Not stated" },
  { label: "Indication", value: (record) => record.indication ?? "Not stated" },
];

export function ComparePage() {
  const { ids, remove } = useCompare();
  const [records, setRecords] = useState<ApprovalRecord[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    void Promise.resolve().then(() => {
      if (!active) return;
      if (ids.length === 0) {
        setRecords([]);
        setError(null);
        setLoading(false);
        return;
      }
      setLoading(true);
      setError(null);
      Promise.all(ids.map((id) => apiGet<ApprovalRecord>(`/api/records/${id}`)))
        .then((loaded) => {
          if (active) setRecords(loaded);
        })
        .catch((cause: unknown) => {
          if (active) {
            setError(cause instanceof Error ? cause.message : "Could not load comparison records.");
            setRecords([]);
          }
        })
        .finally(() => {
          if (active) setLoading(false);
        });
    });
    return () => {
      active = false;
    };
  }, [ids]);

  return (
    <main className="page-wrap page-stack">
      <div className="page-intro">
        <div className="eyebrow">REGULATORY RECORD COMPARISON</div>
        <h1>Compare CDSCO records</h1>
        <p>
          Review factual approval attributes side-by-side. OMII does not rank medicines by
          effectiveness, safety, or suitability.
        </p>
      </div>

      <section className="panel compare-selection">
        <div className="panel-heading">
          <div>
            <h2>Selected records <span className="badge badge-teal">{ids.length}</span></h2>
            <p className="muted small-text">Add records from Search to build your comparison.</p>
          </div>
          <Link className="button button-outline button-small" href="/">
            Find records
          </Link>
        </div>
        {ids.length > 0 && (
          <div className="selected-records">
            {ids.map((id) => (
              <span className="selected-chip" key={id}>
                Record #{id}
                <button aria-label={`Remove record ${id}`} onClick={() => remove(id)} type="button">
                  ×
                </button>
              </span>
            ))}
          </div>
        )}
      </section>

      {loading && <div className="panel loading-panel"><span className="spinner" />Loading selected records…</div>}
      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {!loading && !error && records.length < 2 && (
        <div className="panel empty-state">
          <h2>Select at least two records to compare</h2>
          <p>Use “Add to compare” on search results, then return here.</p>
        </div>
      )}
      {!loading && ids.length >= 2 && records.length >= 2 && (
        <section className="panel comparison-panel" aria-label="Record comparison">
          <div className="table-scroll">
            <table className="data-table comparison-table">
              <thead>
                <tr>
                  <th scope="col">Regulatory attribute</th>
                  {records.map((record) => (
                    <th scope="col" key={record.id}>
                      <Link href={`/records/${record.id}`}>{record.product_name}</Link>
                      <span className="table-subtitle">{record.permission_number ?? "Permission number not stated"}</span>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={row.label}>
                    <th scope="row">{row.label}</th>
                    {records.map((record) => (
                      <td key={record.id}>{row.value(record)}</td>
                    ))}
                  </tr>
                ))}
                <tr>
                  <th scope="row">Source document</th>
                  {records.map((record) => (
                    <td key={record.id}>
                      <a href={record.source.link} rel="noreferrer" target="_blank">
                        {record.source.title || "View source"}
                      </a>
                    </td>
                  ))}
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      )}
      <p className="muted small-text">
        Comparison contains metadata from loaded CDSCO records only; it is not medical advice.
      </p>
    </main>
  );
}
