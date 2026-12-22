import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ApiError } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { Alert } from "../components/ui/Alert";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { Card } from "../components/ui/Card";
import { Spinner } from "../components/ui/Spinner";
import type {
  ProgramSummaryResponse,
  QACitationResponse,
  QAResponse,
  RegulationCatalogItemResponse,
} from "../types/api";
import { getAbstentionInfo } from "../utils/formatters";

interface QAExchange {
  id: string;
  programId: string;
  question: string;
  effectiveOn: string | null;
  regulationVersionId: string | null;
  response: QAResponse;
  askedAt: string;
}

const SAMPLE_QUESTIONS: Array<{ lang: "DE" | "EN"; text: string }> = [
  {
    lang: "DE",
    text: "Welche Frist gilt für die Anmeldung der Masterarbeit?",
  },
  {
    lang: "DE",
    text: "Wie viele Wiederholungsversuche gibt es bei einer Modulprüfung?",
  },
  {
    lang: "EN",
    text: "What are the prerequisites for registering the Master's thesis?",
  },
  {
    lang: "EN",
    text: "How many ECTS credits are required to pass the core modules?",
  },
];

export function QAWorkspacePage() {
  const { apiClient } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();

  const urlProgramId = searchParams.get("programId") ?? "";
  const urlVersionId = searchParams.get("versionId") ?? "";

  const [programs, setPrograms] = useState<ProgramSummaryResponse[]>([]);
  const [programsLoading, setProgramsLoading] = useState(true);
  const [programsError, setProgramsError] = useState<string | null>(null);

  const [selectedProgramId, setSelectedProgramId] = useState<string>(urlProgramId);
  const [regulations, setRegulations] = useState<RegulationCatalogItemResponse[]>([]);

  const [question, setQuestion] = useState("");
  const [effectiveOn, setEffectiveOn] = useState("");
  const [versionFilter, setVersionFilter] = useState(urlVersionId);
  const [submitting, setSubmitting] = useState(false);
  const [validationError, setValidationError] = useState<string | null>(null);
  const [apiError, setApiError] = useState<string | null>(null);

  const [history, setHistory] = useState<QAExchange[]>([]);

  useEffect(() => {
    if (urlProgramId) setSelectedProgramId(urlProgramId);
  }, [urlProgramId]);

  useEffect(() => {
    if (urlVersionId) setVersionFilter(urlVersionId);
  }, [urlVersionId]);

  useEffect(() => {
    let active = true;
    async function loadPrograms() {
      setProgramsLoading(true);
      setProgramsError(null);
      try {
        const res = await apiClient.listPrograms({ limit: 50, offset: 0 });
        if (!active) return;
        setPrograms(res.items);
        setSelectedProgramId((prev) => {
          if (prev && res.items.some((p) => p.id === prev)) return prev;
          if (urlProgramId && res.items.some((p) => p.id === urlProgramId)) return urlProgramId;
          return res.items[0]?.id ?? "";
        });
      } catch (err) {
        if (active) {
          setProgramsError(
            err instanceof ApiError ? err.message : "Failed to load authorized study programs.",
          );
        }
      } finally {
        if (active) setProgramsLoading(false);
      }
    }
    void loadPrograms();
    return () => {
      active = false;
    };
  }, [apiClient, urlProgramId]);

  useEffect(() => {
    if (!selectedProgramId) {
      setRegulations([]);
      return;
    }
    let active = true;
    async function loadRegulations() {
      try {
        const res = await apiClient.listProgramRegulations(selectedProgramId);
        if (active) setRegulations(res.items);
      } catch {
        if (active) setRegulations([]);
      }
    }
    void loadRegulations();
    return () => {
      active = false;
    };
  }, [apiClient, selectedProgramId]);

  const regulationMap = useMemo(() => {
    const map = new Map<string, RegulationCatalogItemResponse>();
    for (const reg of regulations) {
      map.set(reg.id, reg);
    }
    return map;
  }, [regulations]);

  const selectedProgram = useMemo(
    () => programs.find((p) => p.id === selectedProgramId) ?? null,
    [programs, selectedProgramId],
  );

  function handleProgramChange(nextId: string) {
    setSelectedProgramId(nextId);
    setApiError(null);
    setSearchParams({ programId: nextId });
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setValidationError(null);
    setApiError(null);

    const trimmedQuestion = question.trim();
    if (!selectedProgramId) {
      setValidationError("Please select a study program before asking a question.");
      return;
    }
    if (trimmedQuestion.length < 3) {
      setValidationError("Please enter at least 3 non-whitespace characters.");
      return;
    }
    if (trimmedQuestion.length > 2000) {
      setValidationError("Question must not exceed 2000 characters.");
      return;
    }

    const trimmedVersion = versionFilter.trim();
    const trimmedDate = effectiveOn.trim();

    setSubmitting(true);
    try {
      const response = await apiClient.askProgramQuestion(selectedProgramId, {
        question: trimmedQuestion,
        regulation_version_id: trimmedVersion || null,
        effective_on: trimmedDate || null,
      });
      const exchange: QAExchange = {
        id: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
        programId: selectedProgramId,
        question: trimmedQuestion,
        effectiveOn: trimmedDate || null,
        regulationVersionId: trimmedVersion || null,
        response,
        askedAt: new Date().toLocaleTimeString("en-GB", {
          hour: "2-digit",
          minute: "2-digit",
        }),
      };
      setHistory((prev) => [exchange, ...prev]);
      setQuestion("");
    } catch (err) {
      if (err instanceof ApiError) {
        setApiError(
          err.errorCode ? `${err.message} (${err.errorCode})` : err.message,
        );
      } else {
        setApiError("Unable to complete Q&A request.");
      }
    } finally {
      setSubmitting(false);
    }
  }

  function buildCitationLink(programId: string, c: QACitationResponse): string {
    const params = new URLSearchParams({
      programId,
      regulationId: c.regulation_id,
      documentId: c.source_document_id,
      versionId: c.regulation_version_id,
      pageStart: String(c.page_start),
      pageEnd: String(c.page_end),
      chunkId: c.chunk_id,
    });
    return `/programs?${params.toString()}`;
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            Regulation Q&amp;A Workspace
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Ask questions in <strong>Deutsch</strong> or <strong>English</strong>. Answers are
            strictly grounded in authorized regulations with verifiable citations.
          </p>
        </div>
        {selectedProgram && (
          <Link
            to={`/programs?programId=${encodeURIComponent(selectedProgram.id)}`}
            className="inline-flex items-center justify-center rounded-md border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-800 transition-colors hover:bg-slate-100"
          >
            Browse Program Regulations
          </Link>
        )}
      </div>

      <Card
        title="Ask a Regulation Question"
        subtitle="Program-scoped bilingual retrieval (German & English)"
      >
        {programsLoading ? (
          <Spinner label="Loading study programs..." />
        ) : programsError ? (
          <Alert tone="error" title="Could not load programs">
            {programsError}
          </Alert>
        ) : programs.length === 0 ? (
          <Alert tone="info" title="No accessible programs">
            You do not have an active study program membership for Q&amp;A.
          </Alert>
        ) : (
          <form onSubmit={handleSubmit} className="space-y-4" noValidate>
            <div className="grid gap-4 sm:grid-cols-3">
              <div className="sm:col-span-1">
                <label
                  htmlFor="qa-program-select"
                  className="block text-xs font-semibold uppercase tracking-wide text-slate-600"
                >
                  Study Program
                </label>
                <select
                  id="qa-program-select"
                  value={selectedProgramId}
                  onChange={(e) => handleProgramChange(e.target.value)}
                  className="mt-1 block w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-900 focus:outline-none"
                >
                  {programs.map((prog) => (
                    <option key={prog.id} value={prog.id}>
                      {prog.title} ({prog.program_code})
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <label
                  htmlFor="qa-effective-on"
                  className="block text-xs font-semibold uppercase tracking-wide text-slate-600"
                >
                  Effective Date (optional)
                </label>
                <input
                  id="qa-effective-on"
                  type="date"
                  value={effectiveOn}
                  onChange={(e) => setEffectiveOn(e.target.value)}
                  className="mt-1 block w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-900 focus:outline-none"
                />
              </div>

              <div>
                <label
                  htmlFor="qa-version-id"
                  className="block text-xs font-semibold uppercase tracking-wide text-slate-600"
                >
                  Version UUID (optional)
                </label>
                <input
                  id="qa-version-id"
                  type="text"
                  value={versionFilter}
                  onChange={(e) => setVersionFilter(e.target.value)}
                  placeholder="Optional regulation version UUID"
                  className="mt-1 block w-full rounded-md border border-slate-300 bg-white px-3 py-2 font-mono text-xs text-slate-900 placeholder:font-sans placeholder:text-slate-400 focus:border-blue-900 focus:outline-none"
                />
              </div>
            </div>

            <div>
              <label htmlFor="qa-question-input" className="block text-sm font-medium text-slate-800">
                Your Question (Deutsch / English)
              </label>
              <textarea
                id="qa-question-input"
                rows={3}
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="e.g., Welche Frist gilt für die Anmeldung der Masterarbeit? / What are the thesis registration requirements?"
                className="mt-1.5 block w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-blue-900 focus:outline-none"
              />
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <span className="text-xs text-slate-500">Examples:</span>
                {SAMPLE_QUESTIONS.map((sample) => (
                  <button
                    key={sample.text}
                    type="button"
                    onClick={() => setQuestion(sample.text)}
                    className="rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs text-slate-700 transition-colors hover:border-slate-300 hover:bg-slate-100"
                  >
                    <span className="font-semibold text-blue-900">{sample.lang}:</span>{" "}
                    {sample.text}
                  </button>
                ))}
              </div>
            </div>

            {validationError && (
              <Alert tone="error" title="Invalid question">
                {validationError}
              </Alert>
            )}

            {apiError && (
              <Alert tone="error" title="Q&A Request Failed">
                {apiError}
              </Alert>
            )}

            <div className="flex items-center justify-between gap-4">
              <span className="text-xs text-slate-500">
                {regulations.length} regulation(s) available in scope
              </span>
              <Button type="submit" loading={submitting} disabled={!selectedProgramId}>
                Submit Question
              </Button>
            </div>
          </form>
        )}
      </Card>

      {history.length === 0 ? (
        <Card title="Answers & Citations">
          <p className="text-sm text-slate-600">
            Submit a German or English question above to receive an evidence-grounded answer with
            clickable regulation citations, or a safe abstention if evidence is insufficient.
          </p>
        </Card>
      ) : (
        <div className="space-y-4" aria-live="polite">
          {history.map((item) => {
            const res = item.response;
            const abstention = res.abstained ? getAbstentionInfo(res.abstention_reason) : null;

            return (
              <Card
                key={item.id}
                title={item.question}
                subtitle={`Asked at ${item.askedAt}${item.effectiveOn ? ` · Effective ${item.effectiveOn}` : ""}`}
              >
                <div className="space-y-4">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone={res.abstained ? "warning" : "success"}>
                      {res.abstained ? "Abstained" : "Grounded Answer"}
                    </Badge>
                    {res.abstention_reason && (
                      <Badge tone="neutral">{res.abstention_reason}</Badge>
                    )}
                    <Badge tone={res.reranked ? "info" : "neutral"}>
                      {res.reranked ? "Cross-Encoder Reranked" : "RRF Retrieval"}
                    </Badge>
                    {res.multi_regulation_used && (
                      <Badge tone="info">
                        Multi-Regulation ({res.regulations_consulted_count ?? 0} regulations,{" "}
                        {res.cross_reference_hops ?? 0} hop(s))
                      </Badge>
                    )}
                    {res.provider_id && res.model_id && (
                      <span className="text-xs text-slate-500">
                        Model: {res.provider_id}/{res.model_id}
                      </span>
                    )}
                  </div>

                  {res.retrieval_fallback_reason && (
                    <Alert tone="info" title="Retrieval Fallback Notice">
                      Reranking fell back to deterministic RRF ({res.retrieval_fallback_reason}).
                    </Alert>
                  )}

                  {res.unresolved_references && res.unresolved_references.length > 0 && (
                    <Alert tone="info" title="Unresolved Cross-References">
                      Some referenced provisions could not be resolved automatically:{" "}
                      {res.unresolved_references.join(", ")}.
                    </Alert>
                  )}

                  {res.inaccessible_references && res.inaccessible_references.length > 0 && (
                    <Alert tone="warning" title="Inaccessible Referenced Regulations">
                      Some referenced provisions are outside your program applicability or
                      visibility scope: {res.inaccessible_references.join(", ")}.
                    </Alert>
                  )}

                  {res.conflicting_provisions && res.conflict_detail && (
                    <Alert tone="warning" title="Conflicting Provisions Detected">
                      {res.conflict_detail}
                    </Alert>
                  )}

                  {res.abstained && abstention ? (
                    <Alert tone={abstention.tone} title={abstention.title}>
                      <p>{abstention.description}</p>
                      {res.answer && (
                        <p className="mt-2 font-medium text-slate-900">{res.answer}</p>
                      )}
                    </Alert>
                  ) : (
                    <div className="rounded-md border border-slate-200 bg-slate-50 p-4 text-sm leading-relaxed text-slate-900 whitespace-pre-wrap">
                      {res.answer}
                    </div>
                  )}

                  <div className="space-y-3">
                    <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-600">
                      Verified Source Citations ({res.citations.length})
                    </h3>

                    {res.citations.length === 0 ? (
                      <p className="text-xs text-slate-500">
                        No verified citations were attached to this response.
                      </p>
                    ) : (
                      <ul className="space-y-3">
                        {res.citations.map((citation, idx) => {
                          const regMeta = regulationMap.get(citation.regulation_id);
                          const pageLabel =
                            citation.page_start === citation.page_end
                              ? `Page ${citation.page_start}`
                              : `Pages ${citation.page_start}–${citation.page_end}`;

                          return (
                            <li
                              key={`${citation.chunk_id}-${idx}`}
                              className="rounded-lg border border-slate-200 bg-white p-3.5"
                            >
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <div className="flex flex-wrap items-center gap-2">
                                  <span className="text-xs font-semibold text-slate-900">
                                    [{idx + 1}]{" "}
                                    {regMeta ? regMeta.title : `Regulation ${citation.regulation_id}`}
                                  </span>
                                  {regMeta?.regulation_code && (
                                    <Badge tone="neutral">{regMeta.regulation_code}</Badge>
                                  )}
                                  <Badge tone="info">
                                    {citation.language.toUpperCase()} · {pageLabel}
                                  </Badge>
                                </div>
                                <Link
                                  to={buildCitationLink(item.programId, citation)}
                                  className="text-xs font-semibold text-blue-900 hover:underline"
                                >
                                  Inspect Regulation &amp; Document Status →
                                </Link>
                              </div>

                              <blockquote className="mt-2 border-l-2 border-blue-900/40 pl-3 text-xs leading-relaxed text-slate-700">
                                {citation.excerpt}
                              </blockquote>

                              <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-500">
                                <span>RRF: {citation.rrf_score.toFixed(4)}</span>
                                {citation.rerank_score !== null && (
                                  <span>Rerank: {citation.rerank_score.toFixed(4)}</span>
                                )}
                                <span className="font-mono">
                                  Doc: {citation.source_document_id}
                                </span>
                                <span className="font-mono">
                                  Version: {citation.regulation_version_id}
                                </span>
                              </div>
                            </li>
                          );
                        })}
                      </ul>
                    )}
                  </div>
                </div>
              </Card>
            );
          })}
        </div>
      )}
    </div>
  );
}
