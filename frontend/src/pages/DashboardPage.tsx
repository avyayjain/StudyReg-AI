import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { ApiError } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { Alert } from "../components/ui/Alert";
import { Badge } from "../components/ui/Badge";
import { Card } from "../components/ui/Card";
import { Spinner } from "../components/ui/Spinner";
import type { ProgramSummaryResponse, RegulationCatalogResponse } from "../types/api";
import { formatApplicabilityScope, formatDate } from "../utils/formatters";

export function DashboardPage() {
  const { user, apiClient } = useAuth();

  const [programs, setPrograms] = useState<ProgramSummaryResponse[]>([]);
  const [programsLoading, setProgramsLoading] = useState(true);
  const [programsError, setProgramsError] = useState<string | null>(null);

  const [selectedProgramId, setSelectedProgramId] = useState<string>("");
  const [catalog, setCatalog] = useState<RegulationCatalogResponse | null>(null);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [catalogError, setCatalogError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    async function loadPrograms() {
      setProgramsLoading(true);
      setProgramsError(null);
      try {
        const res = await apiClient.listPrograms({ limit: 50, offset: 0 });
        if (!active) return;
        setPrograms(res.items);
        setSelectedProgramId((prev) =>
          prev && res.items.some((p) => p.id === prev) ? prev : (res.items[0]?.id ?? ""),
        );
      } catch (err) {
        if (active) {
          setProgramsError(
            err instanceof ApiError ? err.message : "Failed to load authorized study programs.",
          );
        }
      } finally {
        if (active) {
          setProgramsLoading(false);
        }
      }
    }
    void loadPrograms();
    return () => {
      active = false;
    };
  }, [apiClient]);

  useEffect(() => {
    if (!selectedProgramId) {
      setCatalog(null);
      setCatalogError(null);
      setCatalogLoading(false);
      return;
    }

    let active = true;
    async function loadRegulations() {
      setCatalogLoading(true);
      setCatalogError(null);
      try {
        const res = await apiClient.listProgramRegulations(selectedProgramId);
        if (active) {
          setCatalog(res);
        }
      } catch (err) {
        if (active) {
          setCatalog(null);
          setCatalogError(
            err instanceof ApiError
              ? err.message
              : "Failed to load regulations for the selected program.",
          );
        }
      } finally {
        if (active) {
          setCatalogLoading(false);
        }
      }
    }
    void loadRegulations();
    return () => {
      active = false;
    };
  }, [apiClient, selectedProgramId]);

  const selectedProgram = useMemo(
    () => programs.find((p) => p.id === selectedProgramId) ?? null,
    [programs, selectedProgramId],
  );

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            Student Dashboard
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Overview of your institutional access, study programs, and current regulations.
          </p>
        </div>
        {selectedProgram && (
          <div className="flex flex-wrap gap-2">
            <Link
              to={`/programs?programId=${encodeURIComponent(selectedProgram.id)}`}
              className="inline-flex items-center justify-center rounded-md border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-800 transition-colors hover:bg-slate-100"
            >
              Explore Regulations
            </Link>
            <Link
              to={`/qa?programId=${encodeURIComponent(selectedProgram.id)}`}
              className="inline-flex items-center justify-center rounded-md bg-blue-900 px-3 py-2 text-sm font-medium text-white transition-colors hover:bg-blue-950"
            >
              Ask Regulation Q&amp;A
            </Link>
          </div>
        )}
      </div>

      <div className="grid gap-6 lg:grid-cols-3">
        <Card
          title="Authenticated Profile"
          subtitle="Verified session & program memberships"
          className="lg:col-span-1"
        >
          <dl className="space-y-3 text-sm">
            <div className="flex items-center justify-between gap-4">
              <dt className="text-slate-600">Account status</dt>
              <dd>
                <Badge tone={user?.is_active ? "success" : "danger"}>
                  {user?.is_active ? "Active" : "Inactive"}
                </Badge>
              </dd>
            </div>
            <div className="flex items-center justify-between gap-4">
              <dt className="text-slate-600">Role</dt>
              <dd className="font-medium text-slate-900">
                {user?.global_role === "platform_admin"
                  ? "Platform Admin"
                  : (user?.memberships[0]?.role.replace("_", " ") ?? "Student")}
              </dd>
            </div>
            <div className="flex items-center justify-between gap-4">
              <dt className="text-slate-600">Memberships</dt>
              <dd className="font-medium text-slate-900">{user?.memberships.length ?? 0}</dd>
            </div>
            <div>
              <dt className="text-slate-600">User ID</dt>
              <dd className="mt-0.5 truncate font-mono text-xs text-slate-700" title={user?.user_id}>
                {user?.user_id}
              </dd>
            </div>
          </dl>

          {user && user.memberships.length > 0 && (
            <div className="mt-4 border-t border-slate-200 pt-3">
              <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                Active Grants
              </h3>
              <ul className="mt-2 space-y-2">
                {user.memberships.map((m) => (
                  <li
                    key={`${m.study_program_id}-${m.role}`}
                    className="flex items-center justify-between gap-2 rounded-md bg-slate-50 px-2.5 py-1.5 text-xs"
                  >
                    <span className="truncate font-mono text-slate-700" title={m.study_program_id}>
                      {m.study_program_id.slice(0, 8)}…
                    </span>
                    <div className="flex items-center gap-1.5">
                      <Badge tone="neutral">{m.role}</Badge>
                      <Badge tone={m.status === "active" ? "success" : "warning"}>
                        {m.status}
                      </Badge>
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </Card>

        <Card
          title="Accessible Study Programs"
          subtitle="Select a program to inspect its currently applicable regulations"
          className="lg:col-span-2"
        >
          {programsLoading ? (
            <Spinner label="Loading study programs..." />
          ) : programsError ? (
            <Alert tone="error" title="Could not load programs">
              {programsError}
            </Alert>
          ) : programs.length === 0 ? (
            <Alert tone="info" title="No study programs assigned">
              No active study programs are currently assigned to your account. Contact your
              program coordinator if you believe this is an error.
            </Alert>
          ) : (
            <div className="grid gap-3 sm:grid-cols-2">
              {programs.map((prog) => {
                const isSelected = prog.id === selectedProgramId;
                return (
                  <button
                    key={prog.id}
                    type="button"
                    onClick={() => setSelectedProgramId(prog.id)}
                    aria-pressed={isSelected}
                    className={`flex flex-col justify-between rounded-lg border p-4 text-left transition-colors ${
                      isSelected
                        ? "border-blue-900 bg-blue-50/60 ring-1 ring-blue-900"
                        : "border-slate-200 bg-white hover:border-slate-300 hover:bg-slate-50"
                    }`}
                  >
                    <div>
                      <div className="flex items-start justify-between gap-2">
                        <span className="font-semibold text-slate-900">{prog.title}</span>
                        <Badge tone="neutral">{prog.default_language.toUpperCase()}</Badge>
                      </div>
                      <p className="mt-1 text-xs text-slate-600">
                        {prog.program_code} · {prog.degree_type}
                        {prog.faculty ? ` · ${prog.faculty}` : ""}
                      </p>
                    </div>
                    <div className="mt-3 flex items-center justify-between text-xs text-slate-500">
                      <span>Updated {formatDate(prog.updated_at)}</span>
                      {isSelected && (
                        <span className="font-semibold text-blue-900">Selected</span>
                      )}
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </Card>
      </div>

      <Card
        title={
          selectedProgram
            ? `Available Regulations — ${selectedProgram.title}`
            : "Available Regulations"
        }
        subtitle={
          catalog
            ? `Showing ${catalog.total} retrievable regulation(s) as of ${formatDate(catalog.as_of_date)}`
            : "Select a study program above to view its regulations"
        }
      >
        {!selectedProgram ? (
          <p className="text-sm text-slate-600">
            Select a study program to view available regulations.
          </p>
        ) : catalogLoading ? (
          <Spinner label="Loading regulations..." />
        ) : catalogError ? (
          <Alert tone="error" title="Could not load regulations">
            {catalogError}
          </Alert>
        ) : !catalog || catalog.items.length === 0 ? (
          <Alert tone="info" title="No regulations available">
            No currently retrievable regulations were found for {selectedProgram.title}.
          </Alert>
        ) : (
          <ul className="divide-y divide-slate-200">
            {catalog.items.map((reg) => (
              <li
                key={reg.id}
                className="flex flex-col gap-3 py-4 first:pt-0 last:pb-0 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <Link
                      to={`/programs?programId=${encodeURIComponent(selectedProgram.id)}&regulationId=${encodeURIComponent(reg.id)}`}
                      className="text-sm font-semibold text-blue-900 hover:underline"
                    >
                      {reg.title}
                    </Link>
                    {reg.regulation_code && (
                      <Badge tone="neutral">{reg.regulation_code}</Badge>
                    )}
                    <Badge tone="info">{formatApplicabilityScope(reg.applicability_scope)}</Badge>
                  </div>
                  {reg.description && (
                    <p className="line-clamp-2 text-sm text-slate-600">{reg.description}</p>
                  )}
                  <p className="text-xs text-slate-500">
                    Updated {formatDate(reg.updated_at)} · ID:{" "}
                    <span className="font-mono">{reg.id}</span>
                  </p>
                </div>

                <div className="flex shrink-0 items-center gap-2">
                  <Link
                    to={`/programs?programId=${encodeURIComponent(selectedProgram.id)}&regulationId=${encodeURIComponent(reg.id)}`}
                    className="inline-flex items-center justify-center rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-800 transition-colors hover:bg-slate-100"
                  >
                    Inspect Details
                  </Link>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}
