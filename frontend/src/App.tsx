const modules = [
  { title: "Dispatch", detail: "Calls, assignments, job status", state: "Planned" },
  { title: "Rates & Quotes", detail: "Company pricing and estimates", state: "Planned" },
  { title: "Drivers & Fleet", detail: "Drivers, trucks, equipment", state: "Planned" },
  { title: "Vehicles & Impounds", detail: "Inventory, custody, storage", state: "Planned" },
  { title: "Billing", detail: "Invoices, payments, account balances", state: "Planned" },
  { title: "Reports", detail: "Operations and financial visibility", state: "Planned" }
];

export default function App() {
  return (
    <main className="app-shell">
      <header className="topbar">
        <a className="brand" href="/" aria-label="Smarter Tow Management home">
          <span className="brand-mark">ST</span>
          <span>SMARTER <strong>TOW MANAGEMENT</strong></span>
        </a>
        <span className="environment-label">FOUNDATION BUILD</span>
      </header>

      <section className="hero">
        <p className="eyebrow">TOWING OPERATIONS, CONNECTED</p>
        <h1>Run the whole operation.<br /><span>From one smarter platform.</span></h1>
        <p className="hero-copy">
          A clear home for dispatch, drivers, fleet, vehicle inventory, impounds,
          and billing. The foundation is in place; operational modules are being built.
        </p>
      </section>

      <section className="module-section" aria-labelledby="modules-heading">
        <div className="section-heading">
          <div>
            <p className="eyebrow">PLATFORM BLUEPRINT</p>
            <h2 id="modules-heading">Core workspaces</h2>
          </div>
          <span className="module-count">6 planned modules</span>
        </div>
        <div className="module-grid">
          {modules.map((module) => (
            <article className="module-card" key={module.title}>
              <div className="module-card-top">
                <h3>{module.title}</h3>
                <span className="status">{module.state}</span>
              </div>
              <p>{module.detail}</p>
            </article>
          ))}
        </div>
      </section>

      <footer>
        <span>Smarter Tow Management</span>
        <span>Secure by design · Built for towing teams</span>
      </footer>
    </main>
  );
}
