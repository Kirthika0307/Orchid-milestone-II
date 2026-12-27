import Link from "next/link";

import { formatDate, label } from "@/lib/api";
import type { ApprovalRecord } from "@/lib/types";
import { CompareButton } from "./CompareButton";

export function RecordCard({ record }: { record: ApprovalRecord }) {
  return (
    <article className="record-card" id={`record-${record.id}`}>
      <div className="record-card-top">
        <div>
          <div className="badge-row">
            <span className={`badge ${record.is_biosimilar ? "badge-green" : "badge-teal"}`}>
              {record.is_biosimilar
                ? "Biosimilar"
                : record.is_originator
                  ? "Originator"
                  : label(record.category)}
            </span>
            <span className="badge badge-neutral">{label(record.origin)}</span>
            {record.oncology_role && (
              <span className="badge badge-neutral">{label(record.oncology_role)}</span>
            )}
            {record.alerts.length > 0 && (
              <span
                aria-label={`${record.alerts.length} batch-specific NSQ quality alert${record.alerts.length === 1 ? "" : "s"}`}
                className="badge badge-alert"
                title={record.alerts.map((alert) => alert.message).join("\n")}
              >
                ⚠ NSQ alert
              </span>
            )}
          </div>
          <h3 className="record-title">
            <Link href={`/records/${record.id}`}>{record.product_name}</Link>
          </h3>
          <div className="record-subject">
            <p className="muted">
              Active ingredient:{" "}
              <strong title={record.active_ingredient_raw ?? undefined}>
                {record.active_ingredient ?? "Not stated"}
              </strong>
            </p>
            {record.brand_name && <p className="muted">Brand: <strong>{record.brand_name}</strong></p>}
            {record.manufacturer && (
              <p className="muted">
                Manufacturer / importer:{" "}
                <strong title={record.firm_name_raw ?? undefined}>{record.manufacturer}</strong>
              </p>
            )}
            {record.cancer_types.length > 0 && (
              <p className="muted">Cancer type: <strong>{record.cancer_types.map(label).join(", ")}</strong></p>
            )}
          </div>
        </div>
        <div>
          <div className="record-permission">
            <span>{record.permission_number ?? "Permission number not stated"}</span>
            <small>Approved: {formatDate(record.approval_date)}</small>
          </div>
          {record.approval_year && <span className="badge badge-neutral">Year {record.approval_year}</span>}
        </div>
      </div>

      {record.alerts.map((alert, index) => (
        <div className="alert alert-warning" key={`${alert.batch_number ?? "batch"}-${index}`}>
          <strong>Batch-specific CDSCO quality notice</strong>
          <span>
            {alert.message}
            {alert.reason ? ` Reason: ${alert.reason}.` : ""}
          </span>
          <a href={alert.source_url} rel="noreferrer" target="_blank">
            View alert source
          </a>
        </div>
      ))}

      <dl
        className="record-facts"
        title={Object.entries(record.raw_text ?? {})
          .map(([field, value]) => `${label(field)}: ${String(value ?? "Not stated")}`)
          .join("\n")}
      >
        <div>
          <dt>Indication</dt>
          <dd title={record.raw_text?.indication == null ? undefined : String(record.raw_text.indication)}>
            {record.indication || "Indication not stated in the record."}
          </dd>
        </div>
        <div>
          <dt>Dosage form &amp; strength</dt>
          <dd title={record.raw_text?.dosage_form == null ? undefined : String(record.raw_text.dosage_form)}>
            {[record.dosage_form, record.strength, record.route].filter(Boolean).join(" · ") || "Not stated"}
          </dd>
        </div>
      </dl>

      {record.match_reason && (
        <p className="match-reason">
          <strong>Why this matches:</strong> {record.match_reason}
        </p>
      )}
      <div className="record-card-bottom">
        <a
          className="source-link"
          href={record.source.link}
          rel="noreferrer"
          target="_blank"
        >
          {record.source.title || "CDSCO source"}
          {record.source.page ? ` · page ${record.source.page}` : ""}
        </a>
        <div className="action-row">
          <CompareButton id={record.id} />
          <Link className="button button-primary button-small" href={`/records/${record.id}`}>
            View full record
          </Link>
        </div>
      </div>
    </article>
  );
}
