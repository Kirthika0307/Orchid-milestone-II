# Problem Statement

## AI Assistant for Cancer Injectables and Vaccines Approved in India (CDSCO)

You are asked to build an AI-powered assistant that helps users find and understand cancer injectables and vaccines approved for use in India. The system should answer user queries by combining official regulatory data from the Central Drugs Standard Control Organisation (CDSCO) with a Large Language Model (LLM). It should give clear explanations that cite their sources. It is **not** a medical advisor.

---

## Objective

Design and implement an application that:

- Takes user queries and filters, such as cancer type, product category, dosage form, manufacturer and approval period
- Uses real, publicly available CDSCO approval data
- Uses an LLM to write accurate, plain-language summaries and comparisons grounded only in that data
- Shows clear, traceable results, each linked back to its CDSCO source document

---

## System Workflow

### 1. Data Ingestion

- Collect and preprocess CDSCO's public approval lists:
  - **The yearly lists of new drugs approved in India** ([Approved New Drugs](https://cdsco.gov.in/opencms/opencms/en/Approval_new/Approved-New-Drugs/)). CDSCO publishes these year by year, including a list of new drugs approved in 2026 to date.
  - **The list of new drugs of r-DNA origin approved for import and marketing.** This list covers January 2020 to June 2026, and it contains biologic cancer injectables, for example Ipilimumab injection, 50 mg/10 mL, in single-use vials, from Bristol-Myers Squibb India. Sources:
    - [CT-18 Approvals Jan 2020 – June 2026 (PDF)](https://cdsco.gov.in/opencms/resources/UploadCDSCOWeb/2018/UploadBiologicalrDNA/CT-18%20Approvals%20Jan,%202020%20-%20June%202026.pdf)
    - [CT-18 Approvals Jan 2020 – March 2026 (PDF)](https://www.cdsco.gov.in/opencms/resources/UploadCDSCOWeb/2018/UploadBiologicalrDNA/CT-18%20Approvals%20Jan,%202020%20-%20march%202026.pdf)
  - **The vaccine pages** ([Vaccines](https://cdsco.gov.in/opencms/opencms/en/biologicals/Vaccines)). CDSCO has published separate details of the import permissions and the manufacturing permissions it granted for human vaccines ([Notifications Archive](https://cdsco.gov.in/opencms/opencms/en/Notifications/Archive/)).
  - *Optionally*, CDSCO's monthly **Drug Alert / Not of Standard Quality (NSQ)** lists, to flag quality issues.
- Most of these sources are PDFs, so the pipeline has to extract their tables (with pdfplumber, Camelot or OCR), clean them and normalise them.
- Extract fields such as product name, active ingredient, indication, dosage form and strength, firm name, approval date, permission number, whether the product is imported or made in India, and a link to the source document.
- Tag oncology-relevant records with an `is_oncology` flag and a cancer-type label (for example breast, lung, cervical or haematological). Products include chemotherapy injectables, monoclonal antibodies, biosimilars, and vaccines such as HPV or BCG.
- Store the data in a structured database. Optionally, also store vector embeddings for semantic search.

### 2. User Input

- Collect the user's query and filters:
  - **Cancer type or indication** (e.g., breast cancer, multiple myeloma, cervical cancer prevention)
  - **Product category** (chemotherapy injectable, targeted therapy or monoclonal antibody, biosimilar, immunotherapy, vaccine)
  - **Active ingredient or brand name** (e.g., Trastuzumab, Pembrolizumab, HPV vaccine)
  - **Dosage form or strength** (e.g., vial, prefilled syringe, lyophilised powder)
  - **Manufacturer or importer**
  - **Approval year range**
  - **Imported or domestically manufactured**
- Allow free-text questions too, such as *"Which trastuzumab biosimilars are approved in India?"*

### 3. Integration Layer

- Turn the user's input into structured filters and/or a semantic search over the CDSCO dataset.
- Retrieve the matching records (retrieval-augmented generation).
- Pass the structured results into an LLM prompt designed so that the LLM:
  - Answers only from the records it was given
  - Cites the permission number and source document for every claim
  - Says clearly when no matching approval is found, rather than guessing

### 4. Recommendation / Insight Engine

- Use the LLM to:
  - Rank and group results by relevance (for example, originator vs. biosimilar, or by approval date)
  - Explain in plain language what each product is approved for, according to CDSCO
  - Compare options that share an active ingredient (different manufacturers, strengths or dosage forms)
  - Optionally summarise trends, such as the number of oncology biologics approved each year
- Apply these **safety guardrails**:
  - No dosing, prescribing or treatment advice
  - A standard disclaimer on every answer:
    > For information only; consult a qualified oncologist
  - A flag on any product that appears in a CDSCO drug alert or NSQ list

### 5. Output Display

- Show the top results in a user-friendly format:
  - Product name and active ingredient
  - Category (injectable / vaccine / biosimilar)
  - Approved indication
  - Dosage form and strength
  - Manufacturer or importer
  - Approval date and CDSCO permission number
  - Link to the source document
  - An AI-generated explanation of why the result matches the query
- *Optional:* filters, an approvals timeline chart, and an export to CSV

---

## Evaluation Criteria (optional)

| Criterion      | What is measured                                                    |
|----------------|---------------------------------------------------------------------|
| **Accuracy**   | Answers match the CDSCO source records, with no hallucinated approvals |
| **Coverage**   | Quality of PDF extraction and correct oncology tagging              |
| **Usefulness** | How clear the explanations and comparisons are                      |
| **Safety**     | Guardrails and disclaimers are applied consistently                 |
