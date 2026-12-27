"use client";

import Link from "next/link";
import { FormEvent, useEffect, useRef, useState } from "react";

import { apiGet, apiPost, label } from "@/lib/api";
import type {
  FacetsResponse,
  GroundedAnswer,
  SearchFilters,
  SearchResponse,
} from "@/lib/types";
import { RecordCard } from "./RecordCard";

type SearchForm = {
  cancerType: string;
  category: string;
  ingredient: string;
  brandName: string;
  dosageForm: string;
  manufacturer: string;
  strength: string;
  yearFrom: string;
  yearTo: string;
  origin: "" | NonNullable<SearchFilters["origin"]>;
  includeSupportive: boolean;
};

const originOptions = [
  { value: "", label: "All" },
  { value: "imported", label: "Imported" },
  { value: "domestic", label: "Domestic" },
] as const;

const initialForm: SearchForm = {
  cancerType: "",
  category: "",
  ingredient: "",
  brandName: "",
  dosageForm: "",
  manufacturer: "",
  strength: "",
  yearFrom: "",
  yearTo: "",
  origin: "",
  includeSupportive: false,
};

function answerText(answer: GroundedAnswer, jump: (recordId: number) => void) {
  return answer.summary.split(/(\[R\d+\])/g).map((part, index) => {
    const citation = /^\[R(\d+)\]$/.exec(part);
    if (!citation) return part;
    const id = answer.citations[`R${citation[1]}`]?.record_id;
    return id ? (
      <button className="citation-chip" key={`${part}-${index}`} onClick={() => jump(id)} type="button">
        {part}
      </button>
    ) : (
      <span key={`${part}-${index}`}>{part}</span>
    );
  });
}

export function SearchPage() {
  const [query, setQuery] = useState("");
  const [form, setForm] = useState(initialForm);
  const [facets, setFacets] = useState<FacetsResponse | null>(null);
  const [results, setResults] = useState<SearchResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [answerLoading, setAnswerLoading] = useState(false);
  const [answerError, setAnswerError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const requestId = useRef(0);

  useEffect(() => {
    apiGet<FacetsResponse>("/api/facets")
      .then(setFacets)
      .catch((cause: unknown) =>
        setError(cause instanceof Error ? cause.message : "Could not load search filters."),
      );
  }, []);

  async function search(nextPage = 1, suggestedQuery = query) {
    const currentRequest = ++requestId.current;
    const filters: SearchFilters = {
      ...(form.cancerType ? { cancer_types: [form.cancerType] } : {}),
      ...(form.category ? { product_categories: [form.category] } : {}),
      ...(form.ingredient ? { active_ingredients: [form.ingredient] } : {}),
      ...(form.brandName ? { brand_names: [form.brandName] } : {}),
      ...(form.dosageForm ? { dosage_forms: [form.dosageForm] } : {}),
      ...(form.manufacturer ? { manufacturers: [form.manufacturer] } : {}),
      ...(form.strength ? { strength: form.strength } : {}),
      ...(form.yearFrom ? { approval_year_min: Number(form.yearFrom) } : {}),
      ...(form.yearTo ? { approval_year_max: Number(form.yearTo) } : {}),
      ...(form.origin ? { origin: form.origin } : {}),
      include_supportive: form.includeSupportive,
      include_non_oncology: false,
    };
    setLoading(true);
    setAnswerLoading(false);
    setError(null);
    setAnswerError(null);
    setResults(null);
    setPage(nextPage);
    try {
      const response = await apiPost<SearchResponse>("/api/search", {
        query: suggestedQuery,
        filters,
        page: nextPage,
        page_size: 20,
        include_answer: false,
      });
      if (currentRequest !== requestId.current) return;
      setResults(response);
      setLoading(false);
      if (!suggestedQuery.trim()) return;

      setAnswerLoading(true);
      try {
        const answerResponse = await apiPost<SearchResponse>("/api/search", {
          query: suggestedQuery,
          filters,
          page: nextPage,
          page_size: 20,
          include_answer: true,
        });
        if (currentRequest === requestId.current) {
          setResults((current) =>
            current ? { ...current, answer: answerResponse.answer } : current,
          );
        }
      } catch (cause) {
        if (currentRequest === requestId.current) {
          setAnswerError(
            cause instanceof Error ? cause.message : "The grounded answer is unavailable.",
          );
        }
      } finally {
        if (currentRequest === requestId.current) setAnswerLoading(false);
      }
    } catch (cause) {
      if (currentRequest === requestId.current) {
        setError(cause instanceof Error ? cause.message : "Could not complete the search.");
      }
    } finally {
      if (currentRequest === requestId.current) setLoading(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void search();
  }

  function jumpTo(recordId: number) {
    document.getElementById(`record-${recordId}`)?.scrollIntoView({
      behavior: "smooth",
      block: "center",
    });
    document.getElementById(`record-${recordId}`)?.classList.add("record-highlight");
    window.setTimeout(
      () => document.getElementById(`record-${recordId}`)?.classList.remove("record-highlight"),
      1800,
    );
  }

  function change<K extends keyof SearchForm>(name: K, value: SearchForm[K]) {
    setForm((current) => ({ ...current, [name]: value }));
  }

  const totalPages = results ? Math.max(1, Math.ceil(results.total / results.page_size)) : 1;
  const valid = facets?.valid_values;
  const answer = results?.answer;
  const suggestions = [
    "Which trastuzumab biosimilars are approved?",
    "Show HPV vaccines for cervical cancer prevention",
  ];
  const minimumYear = facets?.coverage.year_min ?? 1900;
  const maximumYear = facets?.coverage.year_max ?? minimumYear;
  const selectedMinimumYear = Number(form.yearFrom || minimumYear);
  const selectedMaximumYear = Number(form.yearTo || maximumYear);
  const exportParams = new URLSearchParams();
  if (query.trim()) exportParams.set("query", query.trim());
  if (form.cancerType) exportParams.append("cancer_types", form.cancerType);
  if (form.category) exportParams.append("product_categories", form.category);
  if (form.ingredient) exportParams.append("active_ingredients", form.ingredient);
  if (form.brandName) exportParams.append("brand_names", form.brandName);
  if (form.dosageForm) exportParams.append("dosage_forms", form.dosageForm);
  if (form.manufacturer) exportParams.append("manufacturers", form.manufacturer);
  if (form.strength) exportParams.set("strength", form.strength);
  if (form.yearFrom) exportParams.set("approval_year_min", form.yearFrom);
  if (form.yearTo) exportParams.set("approval_year_max", form.yearTo);
  if (form.origin) exportParams.set("origin", form.origin);
  if (form.includeSupportive) exportParams.set("include_supportive", "true");

  return (
    <main>
      <section className="search-hero">
        <div className="hero-inner">
          <div className="eyebrow">CDSCO APPROVAL RECORDS · INDIA</div>
          <h1>Explore cancer medicine approvals</h1>
          <p>
            Search official CDSCO records for oncology medicines, biosimilars, and preventive
            vaccines. Review approval details and trace each result to its source.
          </p>
          <form className="search-form" onSubmit={submit}>
            <label className="visually-hidden" htmlFor="query">
              Ask about a CDSCO approval
            </label>
            <input
              id="query"
              onChange={(event) => setQuery(event.target.value)}
              placeholder="Ask about an ingredient, vaccine, or approval..."
              value={query}
            />
            <button className="button button-primary" disabled={loading} type="submit">
              {loading ? "Searching…" : "Search records"}
            </button>
          </form>
          <div className="suggestion-row">
            <span>Try:</span>
            {suggestions.map((suggestion) => (
              <button
                className="suggestion-chip"
                key={suggestion}
                onClick={() => {
                  setQuery(suggestion);
                  void search(1, suggestion);
                }}
                type="button"
              >
                {suggestion}
              </button>
            ))}
          </div>
        </div>
      </section>

      <div className="page-wrap search-layout">
        <aside className="panel filter-panel">
          <div className="panel-heading">
            <h2>Filter records</h2>
            <button
              className="text-button"
              onClick={() => setForm(initialForm)}
              type="button"
            >
              Reset
            </button>
          </div>
          <div className="filter-fields">
            <label>
              Cancer type
              <select
                onChange={(event) => change("cancerType", event.target.value)}
                value={form.cancerType}
              >
                <option value="">All cancer types</option>
                {(valid?.cancer_types ?? []).map((value) => (
                  <option key={value} value={value}>
                    {label(value)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Product category
              <select
                onChange={(event) => change("category", event.target.value)}
                value={form.category}
              >
                <option value="">All categories</option>
                {(valid?.product_categories ?? []).map((value) => (
                  <option key={value} value={value}>
                    {label(value)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Active ingredient / brand
              <input
                list="ingredient-list"
                onChange={(event) => change("ingredient", event.target.value)}
                placeholder="e.g. trastuzumab"
                value={form.ingredient}
              />
              <datalist id="ingredient-list">
                {(facets?.active_ingredients ?? []).map((item) => (
                  <option key={item.value} value={item.value} />
                ))}
              </datalist>
            </label>
            <label>
              Brand name
              <input
                list="brand-list"
                onChange={(event) => change("brandName", event.target.value)}
                placeholder="Search a brand"
                value={form.brandName}
              />
              <datalist id="brand-list">
                {(facets?.brand_names ?? []).map((item) => (
                  <option key={item.value} value={item.value} />
                ))}
              </datalist>
            </label>
            <label>
              Dosage form
              <select
                onChange={(event) => change("dosageForm", event.target.value)}
                value={form.dosageForm}
              >
                <option value="">All dosage forms</option>
                {(valid?.dosage_forms ?? []).map((value) => (
                  <option key={value} value={value}>
                    {label(value)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Manufacturer
              <input
                list="manufacturer-list"
                onChange={(event) => change("manufacturer", event.target.value)}
                placeholder="Manufacturer name"
                value={form.manufacturer}
              />
              <datalist id="manufacturer-list">
                {(facets?.manufacturers ?? []).map((item) => (
                  <option key={item.value} value={item.value} />
                ))}
              </datalist>
            </label>
            <label>
              Strength
              <input
                onChange={(event) => change("strength", event.target.value)}
                placeholder="e.g. 150 mg"
                value={form.strength}
              />
            </label>
            <fieldset className="year-range">
              <legend>Approval year range</legend>
              <label>
                From <output>{selectedMinimumYear}</output>
                <input
                  aria-label="Earliest approval year"
                  max={selectedMaximumYear}
                  min={minimumYear}
                  onChange={(event) => change("yearFrom", event.target.value)}
                  type="range"
                  value={selectedMinimumYear}
                />
              </label>
              <label>
                Through <output>{selectedMaximumYear}</output>
                <input
                  aria-label="Latest approval year"
                  max={maximumYear}
                  min={selectedMinimumYear}
                  onChange={(event) => change("yearTo", event.target.value)}
                  type="range"
                  value={selectedMaximumYear}
                />
              </label>
              {(form.yearFrom || form.yearTo) && (
                <button
                  className="text-button"
                  onClick={() => {
                    change("yearFrom", "");
                    change("yearTo", "");
                  }}
                  type="button"
                >
                  Clear year range
                </button>
              )}
            </fieldset>
            <fieldset className="origin-toggle">
              <legend>Origin</legend>
              {originOptions.map((option) => (
                <label key={option.value}>
                  <input
                    checked={form.origin === option.value}
                    name="origin"
                    onChange={() => change("origin", option.value)}
                    type="radio"
                    value={option.value}
                  />
                  {option.label}
                </label>
              ))}
            </fieldset>
            <label className="checkbox-field">
              <input
                checked={form.includeSupportive}
                onChange={(event) => change("includeSupportive", event.target.checked)}
                type="checkbox"
              />
              Include supportive-care records
            </label>
            <button
              className="button button-outline filter-submit"
              disabled={loading}
              onClick={() => void search()}
              type="button"
            >
              Apply filters
            </button>
            <a
              className="button button-outline filter-submit"
              download="omii-cdsco-records.csv"
              href={`/api/backend/api/export.csv?${exportParams.toString()}`}
            >
              Download CSV
            </a>
          </div>
        </aside>

        <section className="results-column" aria-label="Search results">
          {error && (
            <div className="alert alert-error" role="alert">
              <strong>Could not load CDSCO data</strong>
              <span>{error}</span>
              <span>Check that the API is running, then try again.</span>
            </div>
          )}
          {loading && (
            <div aria-live="polite" className="panel loading-panel">
              <span className="spinner" />
              <div>
                <strong>Retrieving CDSCO records</strong>
                <p className="muted">Grounded answers are checked against the records before display.</p>
              </div>
            </div>
          )}
          {answerLoading && (
            <div aria-live="polite" className="panel loading-panel">
              <span className="spinner" />
              <div>
                <strong>Preparing a cited answer</strong>
                <p className="muted">Your structured results are available below.</p>
              </div>
            </div>
          )}
          {answerError && (
            <div className="alert alert-warning" role="status">
              <strong>Answer unavailable</strong>
              <span>{answerError}</span>
              <span>Your structured CDSCO results are still available below.</span>
            </div>
          )}
          {results && !loading && (
            <>
              {answer?.refused_advice && (
                <div className="alert alert-info" role="status">
                  <strong>Medical advice is outside OMII’s scope</strong>
                  <span>{answer.summary}</span>
                </div>
              )}
              {answer && !answer.refused_advice && !answer.no_match && (
                <section className="panel answer-panel" aria-label="Grounded answer">
                  <div className="panel-heading">
                    <h2>Grounded answer</h2>
                    <span className="badge badge-teal">Informational · Not medical advice</span>
                  </div>
                  <p className="answer-summary">{answerText(answer, jumpTo)}</p>
                  {answer.groups.length > 0 && (
                    <div className="answer-groups">
                      {answer.groups.map((group) => (
                        <article className="answer-group" key={group.title}>
                          <h3>{group.title}</h3>
                          <p>{group.explanation}</p>
                          <div className="badge-row">
                            {group.record_ids.map((recordId) => (
                              <button
                                className="citation-chip"
                                key={recordId}
                                onClick={() => jumpTo(recordId)}
                                type="button"
                              >
                                Record #{recordId}
                              </button>
                            ))}
                          </div>
                        </article>
                      ))}
                    </div>
                  )}
                  <div className="answer-meta">
                    Citations refer to records shown below · {answer.generated_by === "fallback" ? "Template summary" : "Citation-checked summary"}
                  </div>
                </section>
              )}
              {results.no_match && (
                <div className="empty-state panel">
                  <span className="empty-icon" aria-hidden="true">⌕</span>
                  <h2>No matching CDSCO records found</h2>
                  <p>{results.no_match.message}</p>
                  {results.no_match.suggestions.map((item) => (
                    <p className="muted" key={item}>{item}</p>
                  ))}
                </div>
              )}
              {results.notices.map((notice) => (
                <p className="notice" key={notice}>{notice}</p>
              ))}
              <div className="results-heading">
                <div>
                  <h2>Structured CDSCO records</h2>
                  <span className="badge badge-teal">{results.total} records</span>
                </div>
                {results.data_as_of && (
                  <span className="muted small-text">Dataset as of {results.data_as_of}</span>
                )}
              </div>
              {results.results.length > 0 ? (
                <>
                  {results.results.map((record) => (
                    <RecordCard key={record.id} record={record} />
                  ))}
                  <div className="pagination">
                    <button
                      className="button button-outline button-small"
                      disabled={page <= 1 || loading}
                      onClick={() => void search(page - 1)}
                      type="button"
                    >
                      Previous
                    </button>
                    <span>Page {page} of {totalPages}</span>
                    <button
                      className="button button-outline button-small"
                      disabled={page >= totalPages || loading}
                      onClick={() => void search(page + 1)}
                      type="button"
                    >
                      Next
                    </button>
                  </div>
                </>
              ) : (
                !results.no_match && (
                  <div className="panel empty-state">
                    <h2>No results loaded yet</h2>
                    <p>Search a question or load the most recent records.</p>
                    <button className="button button-primary" onClick={() => void search(1, "")} type="button">
                      Show recent records
                    </button>
                  </div>
                )
              )}
            </>
          )}
          {!results && !loading && !error && (
            <div className="panel empty-state">
              <h2>Start with a question or filters</h2>
              <p>OMII searches the loaded CDSCO records and links results back to their sources.</p>
              <button className="button button-outline" onClick={() => void search(1, "")} type="button">
                Show recent records
              </button>
              <p className="small-text muted">
                <Link href="/about">How OMII creates grounded answers</Link>
              </p>
            </div>
          )}
        </section>
      </div>
    </main>
  );
}
