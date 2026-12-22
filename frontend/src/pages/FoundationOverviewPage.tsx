import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ApiError } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { Alert } from "../components/ui/Alert";
import { Badge } from "../components/ui/Badge";
import { Card } from "../components/ui/Card";
import { Spinner } from "../components/ui/Spinner";
import type { ProgramSummaryResponse } from "../types/api";

export function FoundationOverviewPage() {
  const { user, apiClient } = useAuth();
  const [programs, setPrograms] = useState<ProgramSummaryResponse[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    async function loadPrograms() {
      setLoading(true);
      setError(null);
      try {
        const res = await apiClient.listPrograms({ limit: 50, offset: 0 });
        if (active) {
          setPrograms(res.items);
        }
      } catch (err) {
        if (active) {
          setError(
            err instanceof ApiError ? err.message : "Failed to load authorized study programs.",
          );
        }
      } finally {
        if (active) {
          setLoading(false);
        }
      }
    }
    void loadPrograms();
    return () => {
      active = false;
    };
  }, [apiClient]);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
          Academic Workspace Foundation
        </h1>
        <p className="mt-1 text-sm text-slate-600">
          Authenticated session overview and authorized study program access.
        </p>
      </div>

      <div className="grid gap-4 sm:grid-cols-2">
        <Card title="Session Identity" subtitle="Verified via /api/v1/me">
          <dl className="space-y-2 text-sm">
            <div className="flex justify-between gap-4">
              <dt className="text-slate-600">Account status</dt>
              <dd>
                <Badge tone={user?.is_active ? "success" : "danger"}>
                  {user?.is_active ? "Active" : "Inactive"}
                </Badge>
              </dd>
            </div>
            <div className="flex justify-between gap-4">
              <dt className="text-slate-600">Active memberships</dt>
              <dd className="font-medium text-slate-900">{user?.memberships.length ?? 0}</dd>
            </div>
            <div className="flex justify-between gap-4">
              <dt className="text-slate-600">User ID</dt>
              <dd className="truncate font-mono text-xs text-slate-700">{user?.user_id}</dd>
            </div>
          </dl>
        </Card>

        <Card title="Authorized Programs" subtitle="Verified via /api/v1/programs">
          {loading ? (
            <Spinner label="Loading study programs..." />
          ) : error ? (
            <Alert tone="error">{error}</Alert>
          ) : programs.length === 0 ? (
            <p className="text-sm text-slate-600">No active study programs are assigned.</p>
          ) : (
            <ul className="space-y-2 text-sm">
              {programs.map((prog) => (
                <li
                  key={prog.id}
                  className="flex items-center justify-between rounded-md border border-slate-200 px-3 py-2"
                >
                  <div>
                    <p className="font-medium text-slate-900">{prog.title}</p>
                    <p className="text-xs text-slate-500">
                      {prog.program_code} · {prog.degree_type}
                    </p>
                  </div>
                  <Badge tone="neutral">{prog.default_language.toUpperCase()}</Badge>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>

      <Card
        title="Phase 1H Modules (Next Milestone)"
        subtitle="Protected routes are scaffolded and ready for Phase 1H implementation."
      >
        <div className="flex flex-wrap gap-3">
          <Link
            to="/programs"
            className="inline-flex items-center justify-center rounded-md border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-800 transition-colors hover:bg-slate-100"
          >
            Programs &amp; Regulations
          </Link>
          <Link
            to="/qa"
            className="inline-flex items-center justify-center rounded-md border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-800 transition-colors hover:bg-slate-100"
          >
            Q&amp;A Workspace
          </Link>
        </div>
      </Card>
    </div>
  );
}
