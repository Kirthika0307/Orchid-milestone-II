"use client";

import Link from "next/link";
import { KeyboardEvent, useEffect, useRef, useState } from "react";

import { apiGet, formatDate, label } from "@/lib/api";
import type { ApprovalRecord } from "@/lib/types";
import { CompareButton } from "./CompareButton";

type Tab = "approval" | "patents" | "sources";
const tabs: { id: Tab; title: string }[] = [
  { id: "approval", title: "Approval details" },
  { id: "patents", title: "Patent information" },
  { id: "sources", title: "Sources" },
];

export function RecordDetailPage({ recordId }: { recordId: string }) {
  const [record, setRecord] = useState<ApprovalRecord | null>(null);
  const [activeTab, setActiveTab] = useState<Tab>("approval");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<{ recordId: string; message: string } | null>(null);
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);

  useEffect(() => {
    let active = true;
    void Promise.resolve().then(() => {
      if (!active) return;
      setLoading(true);
      setError(null);
      apiGet<ApprovalRecord>(`/api/records/${encodeURIComponent(recordId)}`)
        .then((value) => {
          if (active) setRecord(value);
        })
        .catch((cause: unknown) => {
          if (active) {
            setError({
              recordId,
              message: cause instanceof Error ? cause.message : "Could not load this record.",
            });
          }
        })
        .finally(() => {
          if (active) setLoading(false);
        });
    });
    return () => {
      active = false;
    };
  }, [recordId]);

  function moveTab(event: KeyboardEvent<HTMLButtonElement>, currentIndex: number) {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const direction = event.key === "ArrowRight" ? 1 : -1;
    const next = (currentIndex + direction + tabs.length) % tabs.length;
    setActiveTab(tabs[next].id);
    tabRefs.current[next]?.focus();
  }

  if (error?.recordId === recordId) {
    return (
      <main className="page-wrap page-stack">
        <div className="alert alert-error" role="alert">{error.message}</div>
        <Link className="button button-outline button-small" href="/">Back to search</Link>
      </main>
    );
  }
  if (loading || !record || String(record.id) !== recordId) {
    return <main className="page-wrap"><div className="panel loading-panel"><span className="spinner" />Loading approval record…</div></main>;
  }

  const rawRows = Object.entries(record.raw_text ?? {});
  return (
    <main className="page-wrap page-stack">
      <div className="record-detail-top">
        <Link className="text-link" href="/">← Back to Search</Link>
        <CompareButton id={record.id} />
      </div>

      <section className="panel record-hero">
        <div>
          <div className="badge-row">
            <span className={`badge ${record.is_biosimilar ? "badge-green" : "badge-teal"}`}>
              {record.is_biosimilar ? "Biosimilar" : record.is_originator ? "Originator" : label(record.category)}
            </span>
            <span className="badge badge-neutral">{label(record.origin)}</span>
            {record.oncology_role && <span className="badge badge-neutral">{label(record.oncology_role)}</span>}
          </div>
          <h1>{record.product_name}</h1>
          <p className="muted">
            Active ingredient: <strong>{record.active_ingredient ?? record.active_ingredient_raw ?? "Not stated"}</strong>
            {record.manufacturer ? ` · ${record.manufacturer}` : ""}
          </p>
        </div>
        <div className="permission-box">
          <span>CDSCO permission number</span>
          <strong>{record.permission_number ?? "Not stated"}</strong>
          <small>Approval date: {formatDate(record.approval_date)}</small>
        </div>
      </section>

      <div className="tab-list" aria-label="Record detail sections" role="tablist">
        {tabs.map((tab, index) => (
          <button
            aria-controls={`panel-${tab.id}`}
            aria-selected={activeTab === tab.id}
            className={`tab-button ${activeTab === tab.id ? "selected" : ""}`}
            id={`tab-${tab.id}`}
            key={tab.id}
            onClick={() => setActiveTab(tab.id)}
            onKeyDown={(event) => moveTab(event, index)}
            ref={(element) => { tabRefs.current[index] = element; }}
            role="tab"
            tabIndex={activeTab === tab.id ? 0 : -1}
            type="button"
          >
            {tab.title}
          </button>
        ))}
      </div>

      {activeTab === "approval" && (
        <section className="detail-grid" id="panel-approval" aria-labelledby="tab-approval" role="tabpanel" tabIndex={0}>
          <div className="detail-main">
            <section className="panel">
              <h2>Approval specifications</h2>
              <dl className="detail-facts">
                <Fact label="Product category" value={label(record.category)} />
                <Fact label="Originator / biosimilar" value={record.is_originator ? "Originator" : record.is_biosimilar ? "Biosimilar" : "Not stated"} />
                <Fact label="Dosage form" value={record.dosage_form || "Not stated"} />
                <Fact label="Strength" value={record.strength || "Not stated"} />
                <Fact label="Approved indication" value={record.indication || "Indication not stated in the CDSCO record"} wide />
                <Fact label="Manufacturer / applicant" value={record.manufacturer || record.firm_name_raw || "Not stated"} wide />
                <Fact label="Cancer types" value={record.cancer_types.map(label).join(", ") || "Not stated"} wide />
              </dl>
            </section>

            {record.alerts.length > 0 ? (
              <section className="panel">
                <h2>NSQ quality alert history</h2>
                {record.alerts.map((alert, index) => (
                  <div className="alert alert-warning" key={`${alert.alert_month}-${index}`}>
                    <strong>Batch-specific notice · {alert.batch_number || "Batch not stated"}</strong>
                    <span>{alert.message}{alert.reason ? ` Reason: ${alert.reason}.` : ""}</span>
                    <a href={alert.source_url} rel="noreferrer" target="_blank">View official alert</a>
                  </div>
                ))}
              </section>
            ) : (
              <section className="panel">
                <h2>NSQ quality alert history</h2>
                <p className="muted">No matching NSQ alerts are returned for this record by the loaded dataset.</p>
              </section>
            )}

            <section className="panel">
              <h2>Raw CDSCO text</h2>
              {rawRows.length ? (
                <div className="table-scroll">
                  <table className="data-table">
                    <thead><tr><th>Field</th><th>Source entry</th></tr></thead>
                    <tbody>
                      {rawRows.map(([name, value]) => (
                        <tr key={name}><th scope="row">{label(name)}</th><td>{String(value ?? "Not stated")}</td></tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : <p className="muted">Raw extracted cells are not available for this record.</p>}
            </section>
          </div>

          <aside className="detail-aside">
            <section className="panel panel-muted">
              <h2>Source document &amp; page</h2>
              <p>{record.source.title || "CDSCO source document"}</p>
              <p className="muted">Page {record.source.page ?? "not stated"}</p>
              <a className="button button-outline button-small" href={record.source.link} rel="noreferrer" target="_blank">
                Open source document
              </a>
            </section>
            <section className="panel">
              <h2>Record provenance</h2>
              <dl className="provenance">
                <Fact label="Record ID" value={String(record.id)} />
                <Fact label="Source ID" value={record.source.source_id || "Not stated"} />
                <Fact label="Fetched" value={formatDate(record.source.fetched_at)} />
                <Fact label="Extraction method" value={record.extraction?.method || "Not stated"} />
                <Fact label="Tagging method" value={record.tag?.method || "Not stated"} />
              </dl>
            </section>
          </aside>
        </section>
      )}

      {activeTab === "patents" && (
        <section className="panel patent-panel" id="panel-patents" aria-labelledby="tab-patents" role="tabpanel" tabIndex={0}>
          <div className="info-banner">
            <strong>Patent information · Not legal advice</strong>
            <p>
              Patent records are separate from CDSCO approval data. CDSCO marketing permission
              does not confirm, grant, or imply patent status.
            </p>
          </div>
          <div className="empty-state">
            <h2>No verified patent information is available for this drug.</h2>
            <p>OMII does not infer patent status from approval records or display unverified patent claims.</p>
            <a className="button button-primary button-small" href="https://iprsearch.ipindia.gov.in/PublicSearch/" rel="noreferrer" target="_blank">
              Search Indian Patent Office register
            </a>
          </div>
        </section>
      )}

      {activeTab === "sources" && (
        <section className="panel" id="panel-sources" aria-labelledby="tab-sources" role="tabpanel" tabIndex={0}>
          <h2>Linked official source</h2>
          <p>{record.source.title || "CDSCO source document"}</p>
          <dl className="detail-facts">
            <Fact label="Covered period" value={[record.source.period_start, record.source.period_end].filter(Boolean).join(" – ") || "Not stated"} />
            <Fact label="Fetched" value={formatDate(record.source.fetched_at)} />
            <Fact label="Source checksum" value={record.source.sha256 || "Not available"} wide />
          </dl>
          <a className="button button-outline button-small" href={record.source.link} rel="noreferrer" target="_blank">Open official source</a>
          <p className="muted small-text">The public CDSCO source is the authority for approval information.</p>
        </section>
      )}
    </main>
  );
}

function Fact({ label: title, value, wide = false }: { label: string; value: string; wide?: boolean }) {
  return (
    <div className={wide ? "fact-wide" : ""}>
      <dt>{title}</dt>
      <dd>{value}</dd>
    </div>
  );
}
