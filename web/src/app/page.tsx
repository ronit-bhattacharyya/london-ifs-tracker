"use client";

import React, { useEffect, useState } from "react";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE || "http://localhost:8000";

interface HotspotRef {
  id: string;
  name: string;
  distance_m: number;
}

interface SearchHit {
  pot_id: string;
  score: number;
  lpa_code: string;
  lpa_name: string;
  funding_stream: string;
  category: string;
  status: string;
  amount_gbp: number;
  planning_ref?: string | null;
  site_address?: string | null;
  ward?: string | null;
  clawback_expiry_date?: string | null;
  clawback_months_left?: number | null;
  nearest_hotspot?: HotspotRef | null;
  description: string;
  report_issue_url?: string | null;
  citation: {
    source_url: string;
    page_number: string;
    table_ref?: string | null;
    verbatim_row_label: string;
  };
}

interface BoroughRow {
  lpa_code: string;
  lpa_name: string;
  compliance_status: string;
  needs_human_review?: number | boolean;
  headline_quarantined?: boolean;
  pots_verified_for_search?: boolean;
  quarantined?: boolean;
  reconciliation_flags?: string[];
  validate_issue_url?: string | null;
  status_caveat?: string | null;
  unspent_borough_cil_gbp?: number | null;
  retained_s106_gbp?: number | null;
  indexed_transport_pots: number;
  ncil_open_bidding_window?: string | null;
}

const isQuarantined = (borough: BoroughRow) =>
  borough.compliance_status !== "legacy_transition" &&
  (typeof borough.quarantined === "boolean"
    ? borough.quarantined
    : Boolean(!borough.pots_verified_for_search && borough.needs_human_review));
const isHeadlineQuarantined = (borough: BoroughRow) =>
  borough.compliance_status !== "legacy_transition" &&
  Boolean(borough.headline_quarantined && !isQuarantined(borough));
const needsHumanReview = (borough: BoroughRow) => Boolean(borough.needs_human_review);
const safeHttpUrl = (value?: string | null): string | null => {
  if (!value) return null;
  const trimmed = value.trim();
  return /^https?:\/\/[^\s<>'"]+$/i.test(trimmed) ? trimmed : null;
};

const gbp = (v?: number | null) =>
  v == null ? "—" : `£${Math.round(v).toLocaleString("en-GB")}`;

export default function LCCBoroughSearchPage() {
  const [boroughs, setBoroughs] = useState<BoroughRow[]>([]);
  const [health, setHealth] = useState<any>(null);
  const [selectedBorough, setSelectedBorough] = useState<string>("Southwark");
  const [query, setQuery] = useState<string>("unspent cycling S106 near dangerous junctions");
  const [stream, setStream] = useState<string>("");
  const [maxClawback, setMaxClawback] = useState<string>("");
  const [loading, setLoading] = useState<boolean>(false);
  const [response, setResponse] = useState<any>(null);
  const [foiText, setFoiText] = useState<string | null>(null);
  const [copied, setCopied] = useState<boolean>(false);

  useEffect(() => {
    fetch(`${API_BASE}/api/health`).then((r) => r.json()).then(setHealth).catch(() => {});
    fetch(`${API_BASE}/api/boroughs`)
      .then((r) => r.json())
      .then((d) => setBoroughs(d.boroughs || []))
      .catch(() => {});
  }, []);

  async function runSearch(e?: React.FormEvent) {
    if (e) e.preventDefault();
    setLoading(true);
    setFoiText(null);
    try {
      const res = await fetch(`${API_BASE}/api/search`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          query,
          borough: selectedBorough || null,
          funding_stream: stream || null,
          max_clawback_months: maxClawback ? Number(maxClawback) : null,
          top_k: 10,
        }),
      });
      const data = await res.json();
      setResponse(data);
    } finally {
      setLoading(false);
    }
  }

  async function loadFoi(code: string) {
    const res = await fetch(`${API_BASE}/api/boroughs/${code}/foi`);
    const data = await res.json();
    setFoiText(data.foi_draft);
  }

  const activeBoroughMeta = boroughs.find((b) => b.lpa_name === selectedBorough);

  return (
    <main className="min-h-screen bg-slate-50 text-slate-900 p-6 md:p-10 max-w-6xl mx-auto">
      <header className="flex flex-col md:flex-row md:items-center md:justify-between gap-4 border-b border-slate-200 pb-6">
        <div>
          <span className="inline-block text-xs font-semibold uppercase tracking-wider bg-emerald-100 text-emerald-800 px-2.5 py-1 rounded-full">
            londonifs.org.uk • Scheduled Daily Sync • 2025/26
          </span>
          <h1 className="text-3xl font-bold mt-2">London IFS Tracker</h1>
          <p className="text-slate-600 mt-1">
            Search indexed developer-funding records with source citations to council statements. Citations are shown for indexed rows; the tracker does not independently certify every classification.
          </p>
        </div>
        {health && (
          <div className="bg-white border border-slate-200 rounded-xl p-3 text-xs text-slate-600 shadow-sm">
            <div><strong>Index built:</strong> {new Date(health.built_at_utc).toLocaleString("en-GB")}</div>
            <div>
              <strong>Indexed Transport Pots:</strong> {health.pots_indexed} (matching MCIL labels filtered: {health.skipped_mcil}
              {health.quarantined_lpas != null ? ` • Quarantined LPAs: ${health.quarantined_lpas}` : ""})
            </div>
          </div>
        )}
      </header>

      {/* What this is / Key legal provisions */}
      <section className="mt-6 bg-white border border-slate-200 rounded-2xl p-5 shadow-sm space-y-4">
        <div>
          <h2 className="text-lg font-bold text-slate-900">What this is</h2>
          <p className="text-sm text-slate-600 mt-1 max-w-4xl">
            When property developers build in London, councils can require them to fund local improvements. This free, independent tracker maintains a coverage register of 34 current London planning authorities plus 1 legacy transition entry (LLDC, whose planning powers returned to boroughs in December 2024). The register is not a claim that every authority has a published or indexed statement; check the borough list for published, missing, and quarantined records. <strong>Cycling and transport pots are indexed today</strong>; wider categories (parks, walking, schools, housing, and air quality) are planned roadmap work. Statements report obligations agreed, receipts, allocations, expenditure, and retained balances separately — a retained balance is not necessarily unallocated or freely available for a new project, and any deadline or spending restriction depends on the source record and, for S106, the individual agreement terms.
          </p>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-4 gap-3 text-xs text-slate-600">
          <div className="bg-slate-50 border border-slate-200 rounded-xl p-3">
            <strong className="block text-slate-900 mb-1">Infrastructure Funding Statements (IFS)</strong>
            Under <em>CIL Regs 2010, Reg 121A (Schedule 2)</em>, <em>contribution receiving authorities</em> must publish an annual statement by 31 December following the reported financial year detailing developer contributions agreed, received, allocated, spent, and retained. Missing 2025/26 statements are flagged rather than estimated.
          </div>
          <div className="bg-slate-50 border border-slate-200 rounded-xl p-3">
            <strong className="block text-slate-900 mb-1">Section 106 (S106)</strong>
            Under the <em>Town and Country Planning Act 1990, s.106</em>, planning obligations can require works or financial contributions. For monetary obligations, any repayment (<strong>clawback</strong>) depends on that agreement&apos;s specific spending and repayment terms.
          </div>
          <div className="bg-slate-50 border border-slate-200 rounded-xl p-3">
            <strong className="block text-slate-900 mb-1">CIL &amp; Neighbourhood CIL</strong>
            A per-square-metre charge under <em>CIL Regs 2010</em>. A local share (15% subject to a statutory cap, or 25% where a neighbourhood plan was in place before the first planning permission for the development or permission was granted by a qualifying neighbourhood development order) passes to a local council where one exists, subject to the statutory exceptions; where there is no local council, the charging authority retains the share and must spend it to support development of the area that generated the receipts. Government guidance recommends engaging local communities on those spending decisions.
          </div>
          <div className="bg-slate-50 border border-slate-200 rounded-xl p-3">
            <strong className="block text-slate-900 mb-1">Mayoral CIL handling (project policy)</strong>
            Mayoral CIL (MCIL1/MCIL2) is collected on behalf of the Mayor for strategic transport infrastructure, including the Elizabeth line. The index filters rows it identifies as Mayoral CIL; this does not independently verify every differently labelled pass-through or every borough total.
          </div>
        </div>
        <div className="bg-blue-50 border border-blue-200 rounded-xl p-3 text-xs text-blue-950">
          <strong>Not an incident-reporting tool:</strong> London IFS Tracker tracks developer funding only — it does not accept road collision or near-miss reports. To report a road traffic incident or upload camera footage, visit the{" "}
          <a href="https://www.met.police.uk/" target="_blank" rel="noreferrer" className="text-blue-700 font-semibold underline">
            Metropolitan Police website
          </a>{" "}
          (or City of London Police / British Transport Police where relevant), or call <strong>101</strong> for non-emergencies. In an emergency, always call <strong>999</strong>.
        </div>
      </section>

      <p className="mt-4 text-sm text-slate-600">
        The coverage selector marks published, missing, legacy, and quarantined entries. Quarantined authorities stay visible in the register and are excluded from search.
      </p>

      {/* Search Form */}
      <form onSubmit={runSearch} className="mt-6 bg-white p-5 rounded-2xl border border-slate-200 shadow-sm space-y-4">
        <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
          <div>
            <label className="block text-xs font-semibold text-slate-600 mb-1">Borough / LPA</label>
            <select
              value={selectedBorough}
              onChange={(e) => setSelectedBorough(e.target.value)}
              className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm bg-white"
            >
              <option value="">All coverage entries</option>
              {boroughs.map((b) => {
                const suffix =
                  b.compliance_status === "published_date_unknown"
                    ? isQuarantined(b)
                      ? "(Published; date unknown; quarantined)"
                      : "(Published; date unknown)"
                    : isQuarantined(b)
                    ? "(Quarantined; excluded from search)"
                    : b.compliance_status === "missing_2025_26"
                    ? "(IFS Missing)"
                    : b.compliance_status === "published_late"
                    ? "(Published late)"
                    : b.compliance_status === "legacy_transition"
                    ? needsHumanReview(b)
                      ? "(Legacy; review pending)"
                      : "(Legacy)"
                    : "";
                return (
                  <option key={b.lpa_code} value={b.lpa_name}>
                    {b.lpa_name}
                    {suffix ? ` ${suffix}` : ""}
                  </option>
                );
              })}
            </select>
          </div>
          <div className="md:col-span-3">
            <label className="block text-xs font-semibold text-slate-600 mb-1">Intelligent Borough Query</label>
            <div className="flex gap-2">
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="e.g. expiring S106 near Old Kent Road, or ward NCIL for cycle hangars..."
                className="flex-1 border border-slate-300 rounded-lg px-3 py-2 text-sm"
              />
              <button
                type="submit"
                disabled={loading}
                className="bg-blue-700 hover:bg-blue-800 text-white font-semibold px-5 py-2 rounded-lg text-sm"
              >
                {loading ? "Searching..." : "Search"}
              </button>
            </div>
          </div>
        </div>

        <div className="flex flex-wrap gap-3 items-center text-xs">
          <select
            value={stream}
            onChange={(e) => setStream(e.target.value)}
            className="border border-slate-300 rounded-lg px-2.5 py-1.5 bg-white"
          >
            <option value="">All Funding Streams</option>
            <option value="S106">Section 106 (S106)</option>
            <option value="Borough_CIL">Strategic Borough CIL</option>
            <option value="Neighbourhood_CIL">Neighbourhood CIL (NCIL)</option>
          </select>
          <select
            value={maxClawback}
            onChange={(e) => setMaxClawback(e.target.value)}
            className="border border-slate-300 rounded-lg px-2.5 py-1.5 bg-white"
          >
            <option value="">Any Clawback Window</option>
            <option value="12">Expiring within 12 months</option>
            <option value="24">Expiring within 24 months</option>
          </select>
          {activeBoroughMeta && (
            <div className="ml-auto text-slate-600">
              Unspent Borough CIL: <strong>{gbp(activeBoroughMeta.unspent_borough_cil_gbp)}</strong> • Retained S106:{" "}
              <strong>{gbp(activeBoroughMeta.retained_s106_gbp)}</strong>
              {isQuarantined(activeBoroughMeta) ? (
                <span
                  title={(activeBoroughMeta.reconciliation_flags || []).join(" | ")}
                  className="ml-2 inline-block bg-red-100 text-red-800 font-semibold px-2 py-0.5 rounded"
                >
                  (Quarantined / unverified)
                </span>
              ) : isHeadlineQuarantined(activeBoroughMeta) ? (
                <span
                  title={
                    (activeBoroughMeta.reconciliation_flags || []).join(" | ") ||
                    activeBoroughMeta.status_caveat ||
                    "Individual transport pots verified; headlines withheld pending council clarification"
                  }
                  className="ml-2 inline-block bg-amber-100 text-amber-900 font-semibold px-2 py-0.5 rounded"
                >
                  {activeBoroughMeta.pots_verified_for_search
                    ? "Pots Verified (Headlines Under Review)"
                    : "Headlines Under Review"}
                </span>
              ) : needsHumanReview(activeBoroughMeta) ? (
                <span
                  title={(activeBoroughMeta.reconciliation_flags || []).join(" | ")}
                  className="ml-2 inline-block bg-red-100 text-red-800 font-semibold px-2 py-0.5 rounded"
                >
                  (Review pending)
                </span>
              ) : null}
            </div>
          )}
        </div>
      </form>

      {/* Unresolved Borough Filter Banner */}
      {response?.borough_unresolved && (
        <div className="mt-6 bg-amber-50 border border-amber-300 rounded-2xl p-5">
          <h2 className="font-bold text-amber-900">Unrecognised Borough / LPA Filter — Fail-Closed</h2>
          <p className="text-sm text-amber-800 mt-1">{response.message}</p>
        </div>
      )}

      {/* Non-Compliant / Quarantined Abstention Banner */}
      {response?.abstained && (
        <div className="mt-6 bg-amber-50 border border-amber-300 rounded-2xl p-5">
          <h2 className="font-bold text-amber-900">
            {response.quarantined
              ? "2025/26 IFS Quarantined Pending Human Audit — Excluded From Search"
              : "Statutory 2025/26 IFS Missing — Zero Figures Fabricated"}
          </h2>
          <p className="text-sm text-amber-800 mt-1">
            {response.message}
            {response.status_caveat
              ? ` ${response.status_caveat}`
              : response.last_checked_date
              ? ` (Last checked: ${response.last_checked_date})`
              : ""}
          </p>
          {Array.isArray(response.verification_needed || response.reconciliation_flags) &&
            (response.verification_needed || response.reconciliation_flags).length > 0 && (
              <ul className="mt-2 list-disc pl-5 text-xs text-amber-900 space-y-0.5">
                {(response.verification_needed || response.reconciliation_flags).map((flag: string, i: number) => (
                  <li key={i}>{flag}</li>
                ))}
              </ul>
            )}
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <button
              onClick={() => loadFoi(response.lpa_code)}
              className="bg-amber-700 text-white text-xs font-semibold px-4 py-2 rounded-lg"
            >
              Generate FOIA 2000 / CIL Reg 121A Request
            </button>
            {response.quarantined && safeHttpUrl(response.source_url) && (
              <a
                href={safeHttpUrl(response.source_url)!}
                target="_blank"
                rel="noopener noreferrer"
                className="text-xs font-semibold text-blue-700 underline"
              >
                Open official council source →
              </a>
            )}
            {response.quarantined && safeHttpUrl(response.validate_issue_url) && (
              <a
                href={safeHttpUrl(response.validate_issue_url)!}
                target="_blank"
                rel="noopener noreferrer"
                className="text-xs font-semibold text-amber-900 underline"
              >
                Help validate this report on GitHub →
              </a>
            )}
            {!response.quarantined && safeHttpUrl(response.submit_source_issue_url) && (
              <a
                href={safeHttpUrl(response.submit_source_issue_url)!}
                target="_blank"
                rel="noopener noreferrer"
                className="text-xs font-semibold text-amber-900 underline"
              >
                Spotted a published 2025/26 report? Submit source link on GitHub →
              </a>
            )}
          </div>
          {foiText && (
            <pre className="mt-3 bg-white border border-amber-200 p-3 rounded-lg text-xs whitespace-pre-wrap">
              {foiText}
            </pre>
          )}
        </div>
      )}

      {/* Copy-Paste Councillor Question */}
      {response?.councillor_question_draft && (
        <div className="mt-6 bg-blue-50 border border-blue-200 rounded-2xl p-4 flex flex-col md:flex-row md:items-center justify-between gap-3">
          <p className="text-sm text-blue-950">
            <strong>Ready-to-send Councillor Question:</strong> {response.councillor_question_draft}
          </p>
          <button
            onClick={() => {
              navigator.clipboard.writeText(response.councillor_question_draft);
              setCopied(true);
              setTimeout(() => setCopied(false), 2000);
            }}
            className="shrink-0 bg-blue-700 text-white text-xs font-semibold px-3 py-2 rounded-lg"
          >
            {copied ? "Copied!" : "Copy Draft"}
          </button>
        </div>
      )}

      {/* Results List */}
      <section className="mt-6 space-y-4">
        {(response?.results || []).map((hit: SearchHit) => (
          <article key={hit.pot_id} className="bg-white border border-slate-200 rounded-2xl p-5 shadow-sm">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-xs font-bold bg-slate-100 text-slate-800 px-2 py-0.5 rounded">
                    {hit.lpa_name}
                  </span>
                  <span className="text-xs font-semibold bg-indigo-100 text-indigo-800 px-2 py-0.5 rounded">
                    {hit.funding_stream.replace("_", " ")}
                  </span>
                  <span className="text-xs font-semibold bg-emerald-100 text-emerald-800 px-2 py-0.5 rounded">
                    {hit.status.replace("_", " ")}
                  </span>
                  {hit.clawback_expiry_date && (
                    <span className="text-xs font-semibold bg-rose-100 text-rose-800 px-2 py-0.5 rounded">
                      Clawback: {hit.clawback_expiry_date} ({hit.clawback_months_left}m left)
                    </span>
                  )}
                </div>
                <h3 className="text-lg font-bold mt-2">{hit.site_address || hit.ward}</h3>
                <p className="text-sm text-slate-700 mt-1">{hit.description}</p>
              </div>
              <div className="text-right">
                <div className="text-2xl font-extrabold text-blue-800">{gbp(hit.amount_gbp)}</div>
                {hit.planning_ref && <div className="text-xs text-slate-500">Ref: {hit.planning_ref}</div>}
              </div>
            </div>

            {hit.nearest_hotspot && (
              <div className="mt-3 text-xs bg-red-50 border border-red-200 text-red-900 px-3 py-2 rounded-lg">
                <strong>LCC Danger Hotspot Match:</strong> {hit.nearest_hotspot.name} ({Math.round(hit.nearest_hotspot.distance_m)}m away)
              </div>
            )}

            <div className="mt-3 pt-3 border-t border-slate-100 text-xs text-slate-500 flex flex-wrap justify-between gap-2">
              <span>
                <strong>Audit Citation:</strong> p.{hit.citation.page_number} — &ldquo;{hit.citation.verbatim_row_label}&rdquo;
              </span>
              <span className="flex flex-wrap items-center gap-3">
                {safeHttpUrl(hit.report_issue_url) && (
                  <a
                    href={safeHttpUrl(hit.report_issue_url)!}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="text-blue-700 font-semibold hover:underline"
                  >
                    Report data issue
                  </a>
                )}
                {safeHttpUrl(hit.citation.source_url) && (
                  <a
                    href={safeHttpUrl(hit.citation.source_url)!}
                    target="_blank"
                    rel="noreferrer"
                    className="text-blue-700 font-semibold hover:underline"
                  >
                    Open Official Council PDF →
                  </a>
                )}
              </span>
            </div>
          </article>
        ))}
      </section>

      <footer className="mt-10 pt-4 border-t border-slate-200 text-xs text-slate-500 flex flex-wrap justify-between gap-2">
        <span>
          <strong>London IFS Tracker</strong> (<code>londonifs.org.uk</code>) — Independent pro bono civic-data tracker. Not affiliated with the GLA or any London council.
        </span>
        <span>
          Road safety incident?{" "}
          <a href="https://www.met.police.uk/" target="_blank" rel="noreferrer" className="text-blue-700 font-medium hover:underline">
            Metropolitan Police website
          </a>{" "}
          • Non-emergency: <strong>101</strong> • Emergency: <strong>999</strong>
        </span>
      </footer>
    </main>
  );
}
