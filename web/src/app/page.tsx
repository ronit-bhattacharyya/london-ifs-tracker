"use client";

import React, { useEffect, useRef, useState } from "react";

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
  const [copied, setCopied] = useState<"idle" | "copied" | "failed">("idle");
  const [citationCopied, setCitationCopied] = useState<"idle" | "copied" | "failed">("idle");
  const [activeHit, setActiveHit] = useState<SearchHit | null>(null);
  const [queryInvalid, setQueryInvalid] = useState<boolean>(false);
  const citationDialogRef = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    fetch(`${API_BASE}/api/health`).then((r) => r.json()).then(setHealth).catch(() => {});
    fetch(`${API_BASE}/api/boroughs`)
      .then((r) => r.json())
      .then((d) => setBoroughs(d.boroughs || []))
      .catch(() => {});
  }, []);

  useEffect(() => {
    const dialog = citationDialogRef.current;
    if (!dialog || "closedBy" in HTMLDialogElement.prototype) return;
    const isOutside = (e: PointerEvent) => {
      const r = dialog.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    let pressedOutside = false;
    const onDown = (e: PointerEvent) => { pressedOutside = isOutside(e); };
    const onUp = (e: PointerEvent) => { if (pressedOutside && isOutside(e)) dialog.close(); };
    dialog.addEventListener("pointerdown", onDown);
    dialog.addEventListener("pointerup", onUp);
    return () => {
      dialog.removeEventListener("pointerdown", onDown);
      dialog.removeEventListener("pointerup", onUp);
    };
  }, []);

  useEffect(() => {
    const probe = document.createElement("div");
    (probe as HTMLElement & { popover: string }).popover = "hint";
    if ((probe as HTMLElement & { popover: string }).popover === "hint") return;
    const onBeforeToggle = (event: Event) => {
      const e = event as Event & { newState?: string };
      const target = event.target as HTMLElement | null;
      if (!target || target.getAttribute("popover") !== "hint") return;
      if (e.newState === "open" && target.id && document.querySelector(`[popovertarget="${CSS.escape(target.id)}"]`)) {
        target.setAttribute("popover", "auto");
      }
    };
    document.addEventListener("beforetoggle", onBeforeToggle, true);
    return () => document.removeEventListener("beforetoggle", onBeforeToggle, true);
  }, []);

  function openCitation(hit: SearchHit) {
    setActiveHit(hit);
    setCitationCopied("idle");
    citationDialogRef.current?.showModal();
  }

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
    <main className="min-h-screen bg-slate-50 text-slate-900 dark:bg-slate-950 dark:text-slate-100 p-6 md:p-10 max-w-6xl mx-auto">
      <header className="flex flex-col md:flex-row md:items-center md:justify-between gap-4 border-b border-slate-200 dark:border-slate-800 pb-6">
        <div>
          <span className="inline-block text-xs font-semibold uppercase tracking-wider bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-200 px-2.5 py-1 rounded-full">
            londonifs.org.uk • 2025/26 • Daily sync
          </span>
          <h1 className="text-3xl font-bold mt-2">London IFS Tracker</h1>
          <p className="text-slate-600 dark:text-slate-300 mt-1">
            Search London developer-funding records with direct citations to council Infrastructure Funding Statements.
          </p>
        </div>
        {health && (
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-3 text-xs text-slate-600 dark:text-slate-300 shadow-sm">
            <div><strong className="text-slate-900 dark:text-slate-100">Updated:</strong> {new Date(health.built_at_utc).toLocaleString("en-GB")}</div>
            <div>
              <strong className="text-slate-900 dark:text-slate-100">{health.pots_indexed}</strong> indexed transport pots • {health.skipped_mcil} MCIL filtered
              {health.quarantined_lpas != null ? ` • ${health.quarantined_lpas} quarantined` : ""}
            </div>
          </div>
        )}
      </header>

      {/* What this is / Key legal provisions */}
      <section className="mt-6 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-5 shadow-sm space-y-4">
        <div>
          <h2 className="text-lg font-bold text-slate-900 dark:text-slate-100">About the data</h2>
          <p className="text-sm text-slate-600 dark:text-slate-300 mt-1 max-w-4xl">
            Councils can require property developers to fund local infrastructure. This independent tracker covers 34 current London planning authorities plus 1 legacy transition entry (LLDC, whose planning powers returned to boroughs in December 2024).
          </p>
          <ul className="mt-2 list-disc pl-5 text-sm text-slate-600 dark:text-slate-300 space-y-1 max-w-4xl">
            <li><strong>Scope:</strong> Cycling and transport pots are indexed today; parks, walking, schools, housing, and air quality are on the roadmap.</li>
            <li><strong>Verification:</strong> Citations link directly to council statements; classifications are not independently certified. Quarantined authorities stay listed and are excluded from search.</li>
            <li><strong>Balances:</strong> Retained balances are not necessarily unallocated or available for new projects; spending deadlines depend on each source record and S106 agreement.</li>
          </ul>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-4 gap-3 text-xs text-slate-600 dark:text-slate-300">
          <div className="bg-slate-50 dark:bg-slate-800/70 border border-slate-200 dark:border-slate-700 rounded-xl p-3">
            <strong className="block text-slate-900 dark:text-slate-100 mb-1">Infrastructure Funding Statements (IFS)</strong>
            Under <em>CIL Regs 2010, Reg 121A (Schedule 2)</em>, receiving authorities publish annual figures on contributions agreed, received, allocated, spent, and retained by 31 December. Missing 2025/26 reports are flagged, never estimated.
          </div>
          <div className="bg-slate-50 dark:bg-slate-800/70 border border-slate-200 dark:border-slate-700 rounded-xl p-3">
            <strong className="block text-slate-900 dark:text-slate-100 mb-1">Section 106 (S106)</strong>
            Under the <em>Town and Country Planning Act 1990, s.106</em>, agreements may require works or cash contributions. Any repayment (<strong>clawback</strong>) depends on that agreement&apos;s spending and repayment terms.
          </div>
          <div className="bg-slate-50 dark:bg-slate-800/70 border border-slate-200 dark:border-slate-700 rounded-xl p-3">
            <strong className="block text-slate-900 dark:text-slate-100 mb-1">CIL &amp; Neighbourhood CIL</strong>
            A per-square-metre charge under <em>CIL Regs 2010</em>. A local share (15% capped, or 25% with a qualifying neighbourhood plan or development order) supports the area generating receipts, with community engagement recommended.
          </div>
          <div className="bg-slate-50 dark:bg-slate-800/70 border border-slate-200 dark:border-slate-700 rounded-xl p-3">
            <strong className="block text-slate-900 dark:text-slate-100 mb-1">Mayoral CIL (project policy)</strong>
            MCIL1/MCIL2 funds strategic Mayor/TfL transport (including the Elizabeth line), not borough budgets. Rows identified as Mayoral CIL are filtered from searchable totals; this does not independently verify differently labelled pass-throughs or every borough total.
          </div>
        </div>
        <div className="bg-blue-50 dark:bg-blue-950/60 border border-blue-200 dark:border-blue-800 rounded-xl p-3 text-xs text-blue-950 dark:text-blue-100">
          <strong>Not an incident-reporting tool:</strong> This site tracks developer funding only. To report a road collision or near miss, use the{" "}
          <a href="https://www.met.police.uk/" target="_blank" rel="noreferrer" className="text-blue-700 dark:text-blue-300 font-semibold underline">
            Metropolitan Police website
          </a>{" "}
          (or City of London / British Transport Police), call <strong>101</strong> for non-emergencies, or <strong>999</strong> in an emergency.
        </div>
      </section>

      {/* Search Form */}
      <form onSubmit={runSearch} className="mt-6 bg-white dark:bg-slate-900 p-5 rounded-2xl border border-slate-200 dark:border-slate-800 shadow-sm space-y-4">
        <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
          <div>
            <label htmlFor="borough-select" className="block text-xs font-semibold text-slate-600 dark:text-slate-300 mb-1">Borough / LPA</label>
            <select
              id="borough-select"
              value={selectedBorough}
              onChange={(e) => setSelectedBorough(e.target.value)}
              className="w-full border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2 text-sm bg-white dark:bg-slate-950 text-slate-900 dark:text-slate-100"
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
          <div className="md:col-span-3 query-field">
            <label htmlFor="borough-query" className="block text-xs font-semibold text-slate-600 dark:text-slate-300 mb-1">Search funding records</label>
            <div className="flex gap-2">
              <input
                id="borough-query"
                required
                aria-invalid={queryInvalid}
                aria-describedby={queryInvalid ? "borough-query-error" : undefined}
                value={query}
                onChange={(e) => {
                  setQuery(e.target.value);
                  if (queryInvalid && e.target.value.trim()) setQueryInvalid(false);
                }}
                onBlur={(e) => setQueryInvalid(!e.target.validity.valid)}
                onInvalid={() => setQueryInvalid(true)}
                placeholder="e.g. expiring S106 near Old Kent Road, or ward NCIL for cycle hangars..."
                className="flex-1 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2 text-sm bg-white dark:bg-slate-950 text-slate-900 dark:text-slate-100"
              />
              <button
                type="submit"
                disabled={loading}
                className="bg-blue-700 hover:bg-blue-800 dark:bg-blue-500 dark:hover:bg-blue-400 text-white dark:text-slate-950 font-semibold px-5 py-2 rounded-lg text-sm"
              >
                {loading ? "Searching..." : "Search"}
              </button>
            </div>
            <div id="borough-query-error" className="field-error mt-1.5 text-xs font-medium text-red-700 dark:text-red-300">
              <span role="img" aria-label="Error">⚠</span> Enter a search term (for example, cycle routes, S106, or a ward name).
            </div>
          </div>
        </div>

        <div className="flex flex-wrap gap-3 items-center text-xs">
          <select
            value={stream}
            onChange={(e) => setStream(e.target.value)}
            aria-label="Funding stream"
            className="border border-slate-300 dark:border-slate-700 rounded-lg px-2.5 py-1.5 bg-white dark:bg-slate-950 text-slate-900 dark:text-slate-100"
          >
            <option value="">All Funding Streams</option>
            <option value="S106">Section 106 (S106)</option>
            <option value="Borough_CIL">Strategic Borough CIL</option>
            <option value="Neighbourhood_CIL">Neighbourhood CIL (NCIL)</option>
          </select>
          <span className="inline-flex items-center gap-1.5">
            <select
              value={maxClawback}
              onChange={(e) => setMaxClawback(e.target.value)}
              aria-label="Clawback window"
              className="border border-slate-300 dark:border-slate-700 rounded-lg px-2.5 py-1.5 bg-white dark:bg-slate-950 text-slate-900 dark:text-slate-100"
            >
              <option value="">Any Clawback Window</option>
              <option value="12">Expiring within 12 months</option>
              <option value="24">Expiring within 24 months</option>
            </select>
            <button
              type="button"
              aria-label="More about clawback deadlines"
              className="inline-flex items-center justify-center w-6 h-6 rounded-full border border-slate-300 dark:border-slate-600 bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-200 font-bold text-xs hover:border-blue-600"
              {...({ interestfor: "clawback-tip", popovertarget: "clawback-tip", popovertargetaction: "show" } as Record<string, string>)}
            >
              ?
            </button>
            <div
              id="clawback-tip"
              role="tooltip"
              className="toggletip-popover max-w-xs rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-800 dark:text-slate-100 p-3 text-xs shadow-lg"
              {...({ popover: "hint" } as Record<string, string>)}
            >
              Clawback deadlines are shown only when explicitly recorded in the council source. Any repayment obligation depends on the individual Section 106 agreement.
            </div>
          </span>
          {activeBoroughMeta && (
            <div className="ml-auto text-slate-600 dark:text-slate-300">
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
            onClick={async () => {
              try {
                await navigator.clipboard.writeText(response.councillor_question_draft);
                setCopied("copied");
                setTimeout(() => setCopied("idle"), 2000);
              } catch {
                setCopied("failed");
                setTimeout(() => setCopied("idle"), 2500);
              }
            }}
            aria-live="polite"
            className="shrink-0 bg-blue-700 text-white text-xs font-semibold px-3 py-2 rounded-lg"
          >
            {copied === "copied" ? "Copied!" : copied === "failed" ? "Copy failed" : "Copy Draft"}
          </button>
        </div>
      )}

      {/* Results List */}
      <section className="mt-6 space-y-4">
        {(response?.results || []).map((hit: SearchHit, index: number) => (
          <article
            key={hit.pot_id}
            className={`bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-5 shadow-sm${index >= 3 ? " result-card-deferred" : ""}`}
          >
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-xs font-bold bg-slate-100 dark:bg-slate-800 text-slate-800 dark:text-slate-200 px-2 py-0.5 rounded">
                    {hit.lpa_name}
                  </span>
                  <span className="text-xs font-semibold bg-indigo-100 dark:bg-indigo-950 text-indigo-800 dark:text-indigo-200 px-2 py-0.5 rounded">
                    {hit.funding_stream.replace("_", " ")}
                  </span>
                  <span className="text-xs font-semibold bg-emerald-100 dark:bg-emerald-950 text-emerald-800 dark:text-emerald-200 px-2 py-0.5 rounded">
                    {hit.status.replace("_", " ")}
                  </span>
                  {hit.clawback_expiry_date && (
                    <span className="text-xs font-semibold bg-rose-100 dark:bg-rose-950 text-rose-800 dark:text-rose-200 px-2 py-0.5 rounded">
                      Clawback: {hit.clawback_expiry_date} ({hit.clawback_months_left}m left)
                    </span>
                  )}
                </div>
                <h3 className="text-lg font-bold mt-2">{hit.site_address || hit.ward}</h3>
                <p className="text-sm text-slate-700 dark:text-slate-300 mt-1">{hit.description}</p>
              </div>
              <div className="text-right">
                <div className="text-2xl font-extrabold text-blue-800 dark:text-blue-400">{gbp(hit.amount_gbp)}</div>
                {hit.planning_ref && <div className="text-xs text-slate-500 dark:text-slate-400">Ref: {hit.planning_ref}</div>}
              </div>
            </div>

            {hit.nearest_hotspot && (
              <div className="mt-3 text-xs bg-red-50 dark:bg-red-950/60 border border-red-200 dark:border-red-900 text-red-900 dark:text-red-200 px-3 py-2 rounded-lg">
                <strong>LCC Danger Hotspot Match:</strong> {hit.nearest_hotspot.name} ({Math.round(hit.nearest_hotspot.distance_m)}m away)
              </div>
            )}

            <div className="mt-3 pt-3 border-t border-slate-100 dark:border-slate-800 text-xs text-slate-500 dark:text-slate-400 flex flex-wrap justify-between gap-2">
              <span>
                <strong>Source:</strong> p.{hit.citation.page_number} — &ldquo;{hit.citation.verbatim_row_label}&rdquo;
              </span>
              <span className="flex flex-wrap items-center gap-3">
                <button
                  type="button"
                  onClick={() => openCitation(hit)}
                  className="text-xs font-semibold border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-800 dark:text-slate-100 px-2.5 py-1 rounded-md hover:bg-slate-100 dark:hover:bg-slate-700"
                >
                  Inspect citation
                </button>
                {safeHttpUrl(hit.report_issue_url) && (
                  <a
                    href={safeHttpUrl(hit.report_issue_url)!}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="text-blue-700 dark:text-blue-400 font-semibold hover:underline"
                  >
                    Report issue
                  </a>
                )}
                {safeHttpUrl(hit.citation.source_url) && (
                  <a
                    href={safeHttpUrl(hit.citation.source_url)!}
                    target="_blank"
                    rel="noreferrer"
                    className="text-blue-700 dark:text-blue-400 font-semibold hover:underline"
                  >
                    Official source →
                  </a>
                )}
              </span>
            </div>
          </article>
        ))}
      </section>

      <dialog
        ref={citationDialogRef}
        aria-labelledby="citation-dialog-title"
        className="citation-drawer bg-white dark:bg-slate-900 text-slate-900 dark:text-slate-100 border border-slate-200 dark:border-slate-700 shadow-2xl"
        onClose={() => {
          if (citationDialogRef.current) citationDialogRef.current.returnValue = "";
        }}
        {...({ closedby: "any" } as Record<string, string>)}
      >
        <div className="flex items-center justify-between gap-3 px-5 py-4 border-b border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-800/70">
          <h1 id="citation-dialog-title" className="text-base font-bold">Audit Citation</h1>
          <form method="dialog">
            <button
              type="submit"
              autoFocus
              className="text-xs font-semibold border border-slate-300 dark:border-slate-600 bg-white dark:bg-slate-900 px-3 py-1.5 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800"
            >
              Close
            </button>
          </form>
        </div>
        {activeHit && (
          <div className="p-5 overflow-auto flex-1 space-y-4 text-sm">
            <div>
              <div className="text-xs text-slate-500 dark:text-slate-400">
                {activeHit.lpa_name} • {activeHit.funding_stream.replace("_", " ")} • {activeHit.status.replace("_", " ")}
              </div>
              <div className="text-lg font-bold mt-1">{activeHit.site_address || activeHit.ward || activeHit.pot_id}</div>
              <div className="text-2xl font-extrabold text-blue-800 dark:text-blue-400 mt-1">{gbp(activeHit.amount_gbp)}</div>
            </div>
            <div>
              <div className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400 mb-1">
                Verbatim source row label
              </div>
              <blockquote className="border-l-4 border-blue-600 dark:border-blue-400 bg-slate-50 dark:bg-slate-800 px-3 py-2 rounded-r-lg font-mono text-xs">
                &ldquo;{activeHit.citation.verbatim_row_label}&rdquo;
              </blockquote>
            </div>
            <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1.5 text-xs">
              <dt className="font-semibold text-slate-500 dark:text-slate-400">Page number</dt>
              <dd>{activeHit.citation.page_number}</dd>
              {activeHit.citation.table_ref && (
                <>
                  <dt className="font-semibold text-slate-500 dark:text-slate-400">Table / annex</dt>
                  <dd>{activeHit.citation.table_ref}</dd>
                </>
              )}
              <dt className="font-semibold text-slate-500 dark:text-slate-400">Pot ID</dt>
              <dd className="font-mono">{activeHit.pot_id}</dd>
              {activeHit.planning_ref && (
                <>
                  <dt className="font-semibold text-slate-500 dark:text-slate-400">Planning ref</dt>
                  <dd>{activeHit.planning_ref}</dd>
                </>
              )}
            </dl>
            <div className="flex flex-wrap gap-2 pt-3 border-t border-slate-200 dark:border-slate-800">
              <button
                type="button"
                onClick={async () => {
                  const text = `${activeHit.lpa_name} — ${activeHit.site_address || activeHit.ward || activeHit.pot_id} (${gbp(activeHit.amount_gbp)}) | p.${activeHit.citation.page_number}: "${activeHit.citation.verbatim_row_label}" (${activeHit.citation.source_url})`;
                  try {
                    await navigator.clipboard.writeText(text);
                    setCitationCopied("copied");
                    setTimeout(() => setCitationCopied("idle"), 2000);
                  } catch {
                    setCitationCopied("failed");
                    setTimeout(() => setCitationCopied("idle"), 2500);
                  }
                }}
                aria-live="polite"
                className="bg-blue-700 hover:bg-blue-800 dark:bg-blue-500 text-white dark:text-slate-950 text-xs font-semibold px-3 py-1.5 rounded-lg"
              >
                {citationCopied === "copied" ? "Copied!" : citationCopied === "failed" ? "Copy failed" : "Copy citation"}
              </button>
              {safeHttpUrl(activeHit.citation.source_url) && (
                <a
                  href={safeHttpUrl(activeHit.citation.source_url)!}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-xs font-semibold border border-slate-300 dark:border-slate-600 px-3 py-1.5 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800"
                >
                  Open council source →
                </a>
              )}
            </div>
          </div>
        )}
      </dialog>

      <footer className="mt-10 pt-4 border-t border-slate-200 dark:border-slate-800 text-xs text-slate-500 dark:text-slate-400 flex flex-wrap justify-between gap-2">
        <span>
          <strong>London IFS Tracker</strong> (<code>londonifs.org.uk</code>) — Independent pro bono civic-data tracker. Not affiliated with the GLA or any London council.
        </span>
        <span>
          Road safety incident?{" "}
          <a href="https://www.met.police.uk/" target="_blank" rel="noreferrer" className="text-blue-700 dark:text-blue-400 font-medium hover:underline">
            Metropolitan Police website
          </a>{" "}
          • Non-emergency: <strong>101</strong> • Emergency: <strong>999</strong>
        </span>
      </footer>
    </main>
  );
}
