import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { DISCLAIMER, NOTICE } from "../src/lib/disclaimer";

const record = {
  id: 45,
  product_name: "Trastuzumab Injection",
  brand_name: "Herceptin",
  active_ingredient: "trastuzumab",
  active_ingredient_raw: "Trastuzumab",
  category: "monoclonal_antibody",
  is_biosimilar: false,
  is_originator: true,
  oncology_role: "treatment",
  cancer_types: ["breast"],
  indication: "HER2-positive metastatic breast cancer",
  dosage_form: "lyophilised_powder",
  strength: "440 mg",
  route: "intravenous",
  manufacturer: "Example Pharma India",
  firm_name_raw: "Example Pharma India Pvt Ltd",
  origin: "imported",
  approval_date: "2022-08-05",
  approval_year: 2022,
  permission_number: "BIO/CT-18/2022/0045",
  source: {
    document_id: 1,
    title: "CT-18 Approvals",
    url: "https://cdsco.example/ct18.pdf",
    page: 1,
    link: "https://cdsco.example/ct18.pdf#page=1",
  },
  match_reason: "Active ingredient trastuzumab.",
  alerts: [],
  raw_text: {
    product_name: "Trastuzumab Injection",
    strength: "440 mg lyophilised powder",
  },
};
const latestSearchByPage = new WeakMap<Page, () => { query: string; filters: Record<string, unknown> } | null>();

async function installApiMocks(page: Page) {
  let latestSearch: { query: string; filters: Record<string, unknown> } | null = null;
  await page.route("**/api/backend/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/api/facets")) {
      await route.fulfill({
        json: {
          cancer_types: [{ value: "breast", count: 1 }],
          product_categories: [{ value: "monoclonal_antibody", count: 1 }],
          active_ingredients: [{ value: "trastuzumab", count: 1 }],
          brand_names: [{ value: "Herceptin", count: 1 }],
          manufacturers: [{ value: "Example Pharma India", count: 1 }],
          dosage_forms: [{ value: "lyophilised_powder", count: 1 }],
          origins: [{ value: "imported", count: 1 }],
          valid_values: {
            cancer_types: ["breast"],
            product_categories: ["monoclonal_antibody"],
            dosage_forms: ["lyophilised_powder"],
            origins: ["imported", "domestic"],
          },
          coverage: { year_min: 2020, year_max: 2026 },
        },
      });
      return;
    }

    if (url.pathname.endsWith("/api/export.csv")) {
      await route.fulfill({
        status: 200,
        contentType: "text/csv; charset=utf-8",
        headers: {
          "Content-Disposition": 'attachment; filename="omii-cdsco-records.csv"',
          "X-Disclaimer": DISCLAIMER,
        },
        body: `Disclaimer,${DISCLAIMER}\nNotice,${NOTICE}\nProduct name,Source document\n${record.product_name},${record.source.link}\n`,
      });
      return;
    }

    if (url.pathname.endsWith("/api/search") && route.request().method() === "POST") {
      const body = route.request().postDataJSON() as {
        query?: string;
        filters?: Record<string, unknown>;
        include_answer?: boolean;
      };
      const query = body.query ?? "";
      latestSearch = { query, filters: body.filters ?? {} };
      const noMatch = query.toLowerCase().includes("not approved");
      const refused = query.toLowerCase().includes("dose");
      const answer = body.include_answer
        ? {
            summary: refused
              ? "OMII cannot provide dosing advice. The approval record is still shown below."
              : noMatch
                ? "No matching records were found."
                : "The loaded record lists trastuzumab for HER2-positive metastatic breast cancer. [R1]",
            groups: noMatch
              ? []
              : [{
                  title: "Originator",
                  explanation: "One matching CDSCO record is available.",
                  record_ids: [record.id],
                  labels: ["Trastuzumab"],
                }],
            per_record_reason: { "45": record.match_reason },
            citations: {
              R1: { record_id: record.id, permission_number: record.permission_number },
            },
            no_match: noMatch,
            refused_advice: refused,
            generated_by: "fallback",
            model: null,
            prompt_version: null,
            total_matches: noMatch ? 0 : 1,
            shown: noMatch ? 0 : 1,
          }
        : null;
      await route.fulfill({
        json: {
          answer,
          data_as_of: "2026-12-20",
          dataset_version: "test",
          disclaimer: DISCLAIMER,
          notice: NOTICE,
          intent: refused ? "medical_advice" : "lookup",
          notices: [],
          no_match: noMatch
            ? {
                message: "No matching CDSCO approval was found.",
                suggestions: ["Try another ingredient or brand."],
              }
            : null,
          page: 1,
          page_size: 20,
          results: noMatch ? [] : [record],
          stats: { total_matches: noMatch ? 0 : 1, shown: noMatch ? 0 : 1 },
          total: noMatch ? 0 : 1,
          coverage: { year_min: 2020, year_max: 2026 },
        },
      });
      return;
    }

    await route.fulfill({ status: 404, json: { detail: "Not mocked" } });
  });
  return () => latestSearch;
}

test.beforeEach(async ({ page }) => {
  latestSearchByPage.set(page, await installApiMocks(page));
});

test("searches records, loads the cited answer, and links to the source page", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("Ask about a CDSCO approval").fill("Which trastuzumab approvals are listed?");
  await page.getByRole("button", { name: "Search records" }).click();

  await expect(page.getByRole("heading", { name: "Trastuzumab Injection" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Grounded answer" })).toContainText(
    "HER2-positive metastatic breast cancer",
  );
  await page.getByRole("button", { name: "[R1]" }).click();
  await expect(page.locator("#record-45")).toHaveClass(/record-highlight/);
  await expect(page.getByRole("link", { name: /CT-18 Approvals · page 1/ })).toHaveAttribute(
    "href",
    record.source.link,
  );
});

test("applies structured filters", async ({ page }) => {
  const getLatestSearch = latestSearchByPage.get(page)!;
  await page.goto("/");
  await page.getByLabel("Cancer type").selectOption("breast");
  await page.getByRole("group", { name: "Origin" }).getByLabel("Imported").check();
  await page.getByRole("button", { name: "Apply filters" }).click();
  await expect.poll(() => getLatestSearch()?.filters).toMatchObject({
    cancer_types: ["breast"],
    origin: "imported",
  });
});

test("serves a downloadable CSV containing a disclaimer and source columns", async ({ page }) => {
  await page.goto("/");
  const link = page.getByRole("link", { name: "Download CSV" });
  await expect(link).toHaveAttribute("download", "omii-cdsco-records.csv");
  const response = await link.evaluate(async (anchor) => {
    const result = await fetch((anchor as HTMLAnchorElement).href);
    return {
      status: result.status,
      contentType: result.headers.get("content-type"),
      contentDisposition: result.headers.get("content-disposition"),
      body: await result.text(),
    };
  });
  expect(response.status).toBe(200);
  expect(response.contentType).toContain("text/csv");
  expect(response.contentDisposition).toContain("omii-cdsco-records.csv");
  const csv = response.body;
  expect(csv).toContain(DISCLAIMER);
  expect(csv).toContain("Source document");
  expect(csv).toContain(record.source.link);
});

test("shows an explicit no-match message", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("Ask about a CDSCO approval").fill("Is this not approved?");
  await page.getByRole("button", { name: "Search records" }).click();
  await expect(page.getByRole("heading", { name: "No matching CDSCO records found" })).toBeVisible();
  await expect(page.getByText("No matching CDSCO approval was found.")).toBeVisible();
});

test("refuses a dosing query while keeping the approval record visible", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("Ask about a CDSCO approval").fill("What dose should I take?");
  await page.getByRole("button", { name: "Search records" }).click();
  await expect(page.getByText("Medical advice is outside OMII’s scope")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Trastuzumab Injection" })).toBeVisible();
});

test("keeps the home page free of automated accessibility violations", async ({ page }) => {
  await page.goto("/");
  const results = await new AxeBuilder({ page }).analyze();
  expect(results.violations).toEqual([]);
});
