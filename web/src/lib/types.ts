import type { components } from "./openapi";

export type Facet = {
  value: string;
  count: number;
};
export type ApprovalRecord = {
  id: number;
  product_name: string;
  brand_name: string | null;
  active_ingredient: string | null;
  active_ingredient_raw?: string | null;
  category: string | null;
  is_biosimilar: boolean;
  is_originator: boolean;
  oncology_role: string | null;
  cancer_types: string[];
  indication: string | null;
  dosage_form: string | null;
  strength: string | null;
  route: string | null;
  manufacturer: string | null;
  firm_name_raw?: string | null;
  origin: "imported" | "domestic" | "unknown" | null;
  approval_date: string | null;
  approval_year: number | null;
  permission_number: string | null;
  source: {
    document_id: number;
    title: string | null;
    url: string;
    page: number | null;
    link: string;
    source_id?: string;
    fetched_at?: string;
    period_start?: string | null;
    period_end?: string | null;
    sha256?: string;
    superseded_by?: number | null;
  };
  match_reason?: string | null;
  alerts: Alert[];
  raw_text?: Record<string, unknown>;
  row_index?: number | null;
  strength_parsed?: unknown;
  originator_firm?: string | null;
  is_oncology?: boolean;
  tag?: { method: string | null; confidence: number | null; rationale: string | null };
  extraction?: { method: string | null; confidence: number | null };
  updated_at?: string | null;
  dataset_version?: string | null;
  data_as_of?: string | null;
};

export type Alert = {
  alert_month: string;
  batch_number: string | null;
  reason: string | null;
  match_confidence?: number;
  source_url: string;
  page?: number | null;
  message: string;
};

export type SearchFilters = components["schemas"]["SearchFilters"];

export type GroundedAnswer = {
  summary: string;
  groups: { title: string; explanation: string; record_ids: number[]; labels?: string[] }[];
  per_record_reason: Record<string, string>;
  citations: Record<string, { record_id: number; permission_number: string | null }>;
  no_match: boolean;
  refused_advice: boolean;
  generated_by: string;
  model: string | null;
  prompt_version: string | null;
  total_matches: number;
  shown: number;
  fallback_reason?: string;
};

export type SearchResponse = {
  answer: GroundedAnswer | null;
  data_as_of: string | null;
  dataset_version: string | null;
  disclaimer: string;
  intent: string | null;
  notices: string[];
  no_match: { message: string; suggestions: string[] } | null;
  page: number;
  page_size: number;
  results: ApprovalRecord[];
  stats: Record<string, unknown>;
  total: number;
  coverage: { year_min: number | null; year_max: number | null };
};

export type FacetsResponse = {
  cancer_types: Facet[];
  product_categories: Facet[];
  active_ingredients: Facet[];
  brand_names: Facet[];
  manufacturers: Facet[];
  dosage_forms: Facet[];
  origins: Facet[];
  valid_values: {
    cancer_types: string[];
    product_categories: string[];
    dosage_forms: string[];
    origins: string[];
  };
  coverage: { year_min: number | null; year_max: number | null };
};

export type SourceDocument = {
  id: number;
  source_id: string;
  title: string | null;
  url: string;
  period_start: string | null;
  period_end: string | null;
  fetched_at: string;
  status: string;
  superseded_by: number | null;
  records: number;
  oncology_records: number;
};

export type TrendsResponse = {
  total_records: number;
  source_documents: number;
  coverage: { year_min: number | null; year_max: number | null };
  by_year: { year: number | null; count: number; partial: boolean; label: string }[];
  by_year_category: { year: number; category: string; count: number }[];
  by_category: { category: string; count: number }[];
  top_manufacturers: { manufacturer: string; count: number }[];
  dataset_version: string | null;
  data_as_of: string | null;
};
