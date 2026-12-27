const steps = [
  {
    number: "01",
    title: "Ask a question",
    text: "Enter a natural-language question or narrow the search with structured filters.",
  },
  {
    number: "02",
    title: "Retrieve CDSCO records",
    text: "The service searches the approval records currently loaded in its dataset.",
  },
  {
    number: "03",
    title: "Generate a grounded summary",
    text: "When available, the answer service uses only the retrieved records and cites them.",
  },
  {
    number: "04",
    title: "Validate and show sources",
    text: "Citations and answer text are checked before display. Structured records remain available if answer generation is unavailable.",
  },
];

export default function AboutPage() {
  return (
    <main className="page-wrap page-stack about-page">
      <section className="page-intro">
        <div className="eyebrow">ABOUT THE PROJECT</div>
        <h1>How OMII works</h1>
        <p>
          OMII is an independent information interface for publicly available Central Drugs
          Standard Control Organisation (CDSCO) approval records related to cancer medicines and
          preventive vaccines.
        </p>
      </section>

      <section className="panel workflow-panel">
        <div>
          <div className="eyebrow">FROM QUESTION TO TRACEABLE RECORD</div>
          <h2>Answers are grounded in the loaded source documents</h2>
        </div>
        <ol className="workflow-steps">
          {steps.map((step) => (
            <li key={step.number}>
              <span className="step-number">{step.number}</span>
              <div><h3>{step.title}</h3><p>{step.text}</p></div>
            </li>
          ))}
        </ol>
      </section>

      <section className="info-banner">
        <strong>Not medical advice.</strong> OMII does not recommend medicines or provide dosing,
        prescribing, treatment-choice, safety, or effectiveness advice. Consult a qualified
        oncologist for medical decisions.
      </section>

      <section className="panel">
        <h2>Dataset coverage and limitations</h2>
        <p>
          Search results, summaries, and trend counts depend on the official CDSCO documents that
          have been loaded into the dataset. A missing result does not establish that no approval
          exists. Review the linked source documents for the official record.
        </p>
        <p className="muted">
          OMII is an independent project and is not affiliated with CDSCO.
        </p>
      </section>
    </main>
  );
}
