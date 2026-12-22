import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ApiError } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { VisualCitationViewer } from "../components/citations/VisualCitationViewer";
import { Alert } from "../components/ui/Alert";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { Card } from "../components/ui/Card";
import { Spinner } from "../components/ui/Spinner";
import type {
  CitationDetailResponse,
  DocumentProcessingStatusResponse,
  ProgramSummaryResponse,
  RegulationCatalogItemResponse,
  RegulationCatalogResponse,
} from "../types/api";
import {
  formatApplicabilityScope,
  formatDate,
  formatDateTime,
  formatDocumentType,
  getJobStatusTone,
  getProcessingStatusTone,
} from "../utils/formatters";

export function ProgramsPage() {
  const { apiClient } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();

  const urlProgramId = searchParams.get("programId") ?? "";
  const urlRegulationId = searchParams.get("regulationId") ?? "";
  const urlDocumentId = searchParams.get("documentId") ?? "";
  const urlVersionId = searchParams.get("versionId") ?? "";
  const urlPageStart = searchParams.get("pageStart") ?? "";
  const urlPageEnd = searchParams.get("pageEnd") ?? "";
  const urlChunkId = searchParams.get("chunkId") ?? "";

  const [programs, setPrograms] = useState<ProgramSummaryResponse[]>([]);
  const [programsLoading, setProgramsLoading] = useState(true);
  const [programsError, setProgramsError] = useState<string | null>(null);

  const [selectedProgramId, setSelectedProgramId] = useState<string>(urlProgramId);
  const [catalog, setCatalog] = useState<RegulationCatalogResponse | null>(null);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [filterText, setFilterText] = useState("");
  const [selectedRegulationId, setSelectedRegulationId] = useState<string>(urlRegulationId);

  const [docIdInput, setDocIdInput] = useState<string>(urlDocumentId);
  const [docStatus, setDocStatus] = useState<DocumentProcessingStatusResponse | null>(null);
  const [docLoading, setDocLoading] = useState(false);
  const [docError, setDocError] = useState<string | null>(null);

  const [citationDetail, setCitationDetail] = useState<CitationDetailResponse | null>(null);
  const [citationLoading, setCitationLoading] = useState(false);
  const [citationError, setCitationError] = useState<string | null>(null);
  const [previewBlobUrl, setPreviewBlobUrl] = useState<string | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);

  useEffect(() => {
    if (urlProgramId) setSelectedProgramId(urlProgramId);
  }, [urlProgramId]);

  useEffect(() => {
    if (urlRegulationId) setSelectedRegulationId(urlRegulationId);
  }, [urlRegulationId]);

  useEffect(() => {
    if (urlDocumentId) setDocIdInput(urlDocumentId);
  }, [urlDocumentId]);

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
      setCatalog(null);
      setCatalogError(null);
      return;
    }

    let active = true;
    async function loadCatalog() {
      setCatalogLoading(true);
      setCatalogError(null);
      try {
        const res = await apiClient.listProgramRegulations(selectedProgramId);
        if (!active) return;
        setCatalog(res);
        setSelectedRegulationId((prev) => {
          if (prev && res.items.some((r) => r.id === prev)) return prev;
          if (urlRegulationId && res.items.some((r) => r.id === urlRegulationId)) {
            return urlRegulationId;
          }
          return res.items[0]?.id ?? "";
        });
      } catch (err) {
        if (active) {
          setCatalog(null);
          setCatalogError(
            err instanceof ApiError ? err.message : "Failed to load regulation catalog.",
          );
        }
      } finally {
        if (active) setCatalogLoading(false);
      }
    }
    void loadCatalog();
    return () => {
      active = false;
    };
  }, [apiClient, selectedProgramId, urlRegulationId]);

  const fetchDocumentStatus = useCallback(
    async (programId: string, documentId: string) => {
      const trimmedDoc = documentId.trim();
      if (!programId || !trimmedDoc) {
        setDocError("Select a program and enter a valid Document ID.");
        setDocStatus(null);
        return;
      }
      setDocLoading(true);
      setDocError(null);
      try {
        const statusRes = await apiClient.getDocumentStatus(programId, trimmedDoc);
        setDocStatus(statusRes);
      } catch (err) {
        setDocStatus(null);
        setDocError(
          err instanceof ApiError
            ? err.message
            : "Unable to retrieve document processing status.",
        );
      } finally {
        setDocLoading(false);
      }
    },
    [apiClient],
  );

  useEffect(() => {
    if (selectedProgramId && urlDocumentId) {
      void fetchDocumentStatus(selectedProgramId, urlDocumentId);
    }
  }, [selectedProgramId, urlDocumentId, fetchDocumentStatus]);

  useEffect(() => {
    if (
      !docStatus ||
      !selectedProgramId ||
      (docStatus.processing_status !== "pending" && docStatus.processing_status !== "processing")
    ) {
      return;
    }
    const timer = window.setInterval(() => {
      void fetchDocumentStatus(selectedProgramId, docStatus.document_id);
    }, 3000);
    return () => {
      window.clearInterval(timer);
    };
  }, [docStatus, selectedProgramId, fetchDocumentStatus]);

  useEffect(() => {
    if (!selectedProgramId || !urlChunkId) {
      setCitationDetail(null);
      setCitationError(null);
      setPreviewError(null);
      setPreviewBlobUrl(null);
      return;
    }

    let active = true;
    let createdBlobUrl: string | null = null;

    async function loadCitation() {
      setCitationLoading(true);
      setCitationError(null);
      setPreviewError(null);
      try {
        const detail = await apiClient.getCitationDetail(urlChunkId, selectedProgramId);
        if (!active) return;
        setCitationDetail(detail);
        if (detail.preview_available && detail.preview_url) {
          try {
            const blobUrl = await apiClient.fetchAuthorizedBlobUrl(detail.preview_url);
            if (!active) {
              URL.revokeObjectURL(blobUrl);
              return;
            }
            createdBlobUrl = blobUrl;
            setPreviewBlobUrl(blobUrl);
          } catch (err) {
            if (active) {
              setPreviewBlobUrl(null);
              setPreviewError(
                err instanceof ApiError ? err.message : "Failed to load PDF page preview.",
              );
            }
          }
        } else {
          setPreviewBlobUrl(null);
        }
      } catch (err) {
        if (active) {
          setCitationDetail(null);
          setCitationError(
            err instanceof ApiError ? err.message : "Unable to load citation details.",
          );
        }
      } finally {
        if (active) setCitationLoading(false);
      }
    }

    void loadCitation();
    return () => {
      active = false;
      if (createdBlobUrl) {
        URL.revokeObjectURL(createdBlobUrl);
      }
    };
  }, [apiClient, selectedProgramId, urlChunkId]);

  const selectedProgram = useMemo(
    () => programs.find((p) => p.id === selectedProgramId) ?? null,
    [programs, selectedProgramId],
  );

  const filteredRegulations = useMemo(() => {
    const items = catalog?.items ?? [];
    const q = filterText.trim().toLowerCase();
    if (!q) return items;
    return items.filter(
      (r) =>
        r.title.toLowerCase().includes(q) ||
        (r.regulation_code && r.regulation_code.toLowerCase().includes(q)) ||
        (r.description && r.description.toLowerCase().includes(q)),
    );
  }, [catalog, filterText]);

  const selectedRegulation: RegulationCatalogItemResponse | null = useMemo(() => {
    const items = catalog?.items ?? [];
    return items.find((r) => r.id === selectedRegulationId) ?? null;
  }, [catalog, selectedRegulationId]);

  function handleProgramChange(nextProgramId: string) {
    setSelectedProgramId(nextProgramId);
    setSelectedRegulationId("");
    setDocStatus(null);
    setDocError(null);
    setSearchParams({ programId: nextProgramId });
  }

  function handleSelectRegulation(regId: string) {
    setSelectedRegulationId(regId);
    const nextParams: Record<string, string> = {};
    if (selectedProgramId) nextParams.programId = selectedProgramId;
    nextParams.regulationId = regId;
    setSearchParams(nextParams);
  }

  async function handleDocumentLookup(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await fetchDocumentStatus(selectedProgramId, docIdInput);
  }

  const effectiveVersionId = docStatus?.regulation_version_id || urlVersionId;

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            Programs &amp; Regulation Explorer
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Browse authorized regulations for your study program and inspect source document
            processing status.
          </p>
        </div>
        {selectedProgram && (
          <Link
            to={
              effectiveVersionId
                ? `/qa?programId=${encodeURIComponent(selectedProgram.id)}&versionId=${encodeURIComponent(effectiveVersionId)}`
                : `/qa?programId=${encodeURIComponent(selectedProgram.id)}`
            }
            className="inline-flex items-center justify-center rounded-md bg-blue-900 px-3 py-2 text-sm font-medium text-white transition-colors hover:bg-blue-950"
          >
            Ask Q&amp;A for this Program
          </Link>
        )}
      </div>

      <Card title="Study Program Selection" subtitle="Scoped to your active program memberships">
        {programsLoading ? (
          <Spinner label="Loading study programs..." />
        ) : programsError ? (
          <Alert tone="error" title="Failed to load programs">
            {programsError}
          </Alert>
        ) : programs.length === 0 ? (
          <Alert tone="info" title="No accessible programs">
            No active study programs are assigned to your account.
          </Alert>
        ) : (
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="w-full max-w-md">
              <label
                htmlFor="program-selector"
                className="block text-xs font-semibold uppercase tracking-wide text-slate-600"
              >
                Active Study Program
              </label>
              <select
                id="program-selector"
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
            {selectedProgram && (
              <div className="flex flex-wrap items-center gap-2 text-xs text-slate-600">
                <Badge tone="neutral">{selectedProgram.degree_type}</Badge>
                <Badge tone="info">
                  Default language: {selectedProgram.default_language.toUpperCase()}
                </Badge>
                {selectedProgram.faculty && <span>Faculty: {selectedProgram.faculty}</span>}
              </div>
            )}
          </div>
        )}
      </Card>

      <div className="grid gap-6 lg:grid-cols-12">
        <Card
          title="Regulations"
          subtitle={
            catalog
              ? `${catalog.total} retrievable as of ${formatDate(catalog.as_of_date)}`
              : "Authorized regulations"
          }
          className="lg:col-span-5"
        >
          {catalogLoading ? (
            <Spinner label="Loading regulations..." />
          ) : catalogError ? (
            <Alert tone="error" title="Could not load regulations">
              {catalogError}
            </Alert>
          ) : !catalog || catalog.items.length === 0 ? (
            <Alert tone="info" title="No regulations found">
              No currently retrievable regulations exist for this program.
            </Alert>
          ) : (
            <div className="space-y-3">
              <div>
                <label htmlFor="regulation-filter" className="sr-only">
                  Filter regulations
                </label>
                <input
                  id="regulation-filter"
                  type="search"
                  value={filterText}
                  onChange={(e) => setFilterText(e.target.value)}
                  placeholder="Filter by title or code..."
                  className="block w-full rounded-md border border-slate-300 bg-white px-3 py-1.5 text-sm text-slate-900 placeholder:text-slate-400 focus:border-blue-900 focus:outline-none"
                />
              </div>

              {filteredRegulations.length === 0 ? (
                <p className="text-sm text-slate-600">No regulations match "{filterText}".</p>
              ) : (
                <ul className="space-y-2" aria-label="Program regulations">
                  {filteredRegulations.map((reg) => {
                    const isSelected = reg.id === selectedRegulationId;
                    return (
                      <li key={reg.id}>
                        <button
                          type="button"
                          onClick={() => handleSelectRegulation(reg.id)}
                          aria-pressed={isSelected}
                          className={`w-full rounded-md border p-3 text-left transition-colors ${
                            isSelected
                              ? "border-blue-900 bg-blue-50/70 ring-1 ring-blue-900"
                              : "border-slate-200 bg-white hover:border-slate-300 hover:bg-slate-50"
                          }`}
                        >
                          <div className="flex items-start justify-between gap-2">
                            <span className="text-sm font-semibold text-slate-900">
                              {reg.title}
                            </span>
                            {reg.regulation_code && (
                              <Badge tone="neutral">{reg.regulation_code}</Badge>
                            )}
                          </div>
                          <p className="mt-1 text-xs text-slate-600">
                            {formatApplicabilityScope(reg.applicability_scope)} · Updated{" "}
                            {formatDate(reg.updated_at)}
                          </p>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          )}
        </Card>

        <div className="space-y-6 lg:col-span-7">
          <Card
            title="Regulation Metadata"
            subtitle="Official details returned by the program catalog API"
          >
            {!selectedRegulation ? (
              <p className="text-sm text-slate-600">
                Select a regulation from the list to inspect its metadata.
              </p>
            ) : (
              <div className="space-y-4">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-lg font-semibold text-slate-900">
                    {selectedRegulation.title}
                  </h2>
                  {selectedRegulation.regulation_code && (
                    <Badge tone="neutral">{selectedRegulation.regulation_code}</Badge>
                  )}
                  <Badge tone="info">
                    {formatApplicabilityScope(selectedRegulation.applicability_scope)}
                  </Badge>
                </div>

                <p className="text-sm text-slate-700">
                  {selectedRegulation.description ||
                    "No summary description is recorded for this regulation."}
                </p>

                <dl className="grid gap-3 rounded-md bg-slate-50 p-3 text-xs sm:grid-cols-2">
                  <div>
                    <dt className="font-medium text-slate-500">Regulation ID</dt>
                    <dd className="mt-0.5 break-all font-mono text-slate-800">
                      {selectedRegulation.id}
                    </dd>
                  </div>
                  <div>
                    <dt className="font-medium text-slate-500">Program Default Language</dt>
                    <dd className="mt-0.5 font-medium text-slate-800">
                      {selectedProgram?.default_language.toUpperCase() ?? "—"}
                    </dd>
                  </div>
                  <div>
                    <dt className="font-medium text-slate-500">Created</dt>
                    <dd className="mt-0.5 text-slate-800">
                      {formatDateTime(selectedRegulation.created_at)}
                    </dd>
                  </div>
                  <div>
                    <dt className="font-medium text-slate-500">Last Updated</dt>
                    <dd className="mt-0.5 text-slate-800">
                      {formatDateTime(selectedRegulation.updated_at)}
                    </dd>
                  </div>
                  {urlVersionId && (
                    <div>
                      <dt className="font-medium text-slate-500">Cited Regulation Version ID</dt>
                      <dd className="mt-0.5 break-all font-mono text-slate-800">
                        {urlVersionId}
                      </dd>
                    </div>
                  )}
                  {urlPageStart && (
                    <div>
                      <dt className="font-medium text-slate-500">Cited Page Range</dt>
                      <dd className="mt-0.5 font-medium text-slate-800">
                        {urlPageEnd && urlPageEnd !== urlPageStart
                          ? `Pages ${urlPageStart}–${urlPageEnd}`
                          : `Page ${urlPageStart}`}
                      </dd>
                    </div>
                  )}
                </dl>
              </div>
            )}
          </Card>

          <Card
            title="Document Processing Status"
            subtitle="Inspect ingestion status for an authorized source document"
          >
            <div className="space-y-4">
              <Alert tone="info" title="Read-Only Student Access">
                Official PDF uploads are restricted to program coordinators and platform
                administrators. Students can inspect processing status for authorized documents
                using a Document ID (including links from Q&amp;A citations).
              </Alert>

              <form onSubmit={handleDocumentLookup} className="flex flex-col gap-2 sm:flex-row">
                <div className="flex-1">
                  <label htmlFor="document-id-input" className="sr-only">
                    Document ID
                  </label>
                  <input
                    id="document-id-input"
                    type="text"
                    value={docIdInput}
                    onChange={(e) => setDocIdInput(e.target.value)}
                    placeholder="Enter Source Document UUID..."
                    className="block w-full rounded-md border border-slate-300 bg-white px-3 py-2 font-mono text-xs text-slate-900 placeholder:font-sans placeholder:text-slate-400 focus:border-blue-900 focus:outline-none"
                  />
                </div>
                <Button type="submit" loading={docLoading} disabled={!selectedProgramId}>
                  Check Status
                </Button>
              </form>

              {docError && (
                <Alert tone="error" title="Document Status Error">
                  {docError}
                </Alert>
              )}

              {docStatus && (
                <div className="space-y-3 rounded-md border border-slate-200 bg-slate-50 p-4 text-sm">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="font-semibold text-slate-900">Processing Status:</span>
                      <Badge tone={getProcessingStatusTone(docStatus.processing_status)}>
                        {docStatus.processing_status}
                      </Badge>
                    </div>
                    <div className="flex items-center gap-2">
                      <Badge tone="neutral">{docStatus.language.toUpperCase()}</Badge>
                      <Badge tone="neutral">
                        {formatDocumentType(docStatus.document_type)}
                      </Badge>
                      <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        loading={docLoading}
                        onClick={() =>
                          void fetchDocumentStatus(selectedProgramId, docStatus.document_id)
                        }
                      >
                        Refresh
                      </Button>
                    </div>
                  </div>

                  <dl className="grid gap-2 text-xs sm:grid-cols-2">
                    <div>
                      <dt className="font-medium text-slate-500">Document ID</dt>
                      <dd className="break-all font-mono text-slate-800">
                        {docStatus.document_id}
                      </dd>
                    </div>
                    <div>
                      <dt className="font-medium text-slate-500">Regulation Version ID</dt>
                      <dd className="break-all font-mono text-slate-800">
                        {docStatus.regulation_version_id}
                      </dd>
                    </div>
                    <div>
                      <dt className="font-medium text-slate-500">Page Count</dt>
                      <dd className="text-slate-800">{docStatus.page_count ?? "—"}</dd>
                    </div>
                    <div>
                      <dt className="font-medium text-slate-500">Last Updated</dt>
                      <dd className="text-slate-800">{formatDateTime(docStatus.updated_at)}</dd>
                    </div>
                  </dl>

                  {docStatus.latest_job && (
                    <div className="border-t border-slate-200 pt-3">
                      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                        <span className="font-semibold text-slate-700">
                          Latest Ingestion Job (Attempt #{docStatus.latest_job.attempt_number})
                        </span>
                        <div className="flex items-center gap-2">
                          <Badge tone="neutral">{docStatus.latest_job.job_type}</Badge>
                          <Badge tone={getJobStatusTone(docStatus.latest_job.status)}>
                            {docStatus.latest_job.status}
                          </Badge>
                        </div>
                      </div>
                      <p className="mt-1 text-xs text-slate-600">
                        Started: {formatDateTime(docStatus.latest_job.started_at)} · Completed:{" "}
                        {formatDateTime(docStatus.latest_job.completed_at)}
                      </p>
                    </div>
                  )}
                </div>
              )}
            </div>
          </Card>

          {(urlChunkId || citationLoading || citationDetail || citationError) && (
            <Card
              title="Visual Citation Evidence"
              subtitle="Verified PDF page preview and highlighted source coordinates"
            >
              {citationLoading ? (
                <Spinner label="Loading citation evidence..." />
              ) : citationError ? (
                <Alert tone="error" title="Citation Load Error">
                  {citationError}
                </Alert>
              ) : citationDetail ? (
                <VisualCitationViewer
                  citation={citationDetail}
                  previewImageUrl={previewBlobUrl}
                  previewError={previewError}
                />
              ) : null}
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
