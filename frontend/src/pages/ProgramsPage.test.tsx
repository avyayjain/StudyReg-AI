import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { StudyRegApiClient } from "../api/client";
import { AppRoutes } from "../App";
import { AuthProvider } from "../auth/AuthContext";

function makeClientFactory(fetchImpl: typeof fetch) {
  return (options: { getToken: () => string | null; onUnauthorized: () => void }) =>
    new StudyRegApiClient({
      baseUrl: "",
      getToken: options.getToken,
      onUnauthorized: options.onUnauthorized,
      fetchImpl,
    });
}

describe("ProgramsPage — Regulation Explorer & Document Status", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
  });

  it("displays regulations, read-only upload notice, and document processing status", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/session")) {
        return new Response(
          JSON.stringify({
            csrf_token: "csrf-test",
            auth_method: "cookie",
            user: {
              user_id: "u-1",
              global_role: null,
              is_active: true,
              memberships: [
                {
                  study_program_id: "prog-1",
                  institution_id: "inst-1",
                  role: "student",
                  status: "active",
                  expires_at: null,
                },
              ],
            },
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/programs?")) {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: "prog-1",
                institution_id: "inst-1",
                program_code: "CS-MSC",
                title: "Computer Science M.Sc.",
                degree_type: "Master",
                faculty: "Informatics",
                default_language: "de",
                corpus_fingerprint: null,
                is_active: true,
                created_at: "2026-01-01T00:00:00Z",
                updated_at: "2026-12-01T00:00:00Z",
              },
            ],
            limit: 50,
            offset: 0,
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/programs/prog-1/regulations")) {
        return new Response(
          JSON.stringify({
            study_program_id: "prog-1",
            as_of_date: "2026-12-22",
            total: 2,
            items: [
              {
                id: "reg-1",
                title: "Rahmenprüfungsordnung",
                regulation_code: "RPO-2023",
                description: "Framework examination rules.",
                applicability_scope: "institution_wide",
                created_at: "2026-01-01T00:00:00Z",
                updated_at: "2026-12-01T00:00:00Z",
              },
              {
                id: "reg-2",
                title: "Fachprüfungsordnung Informatik",
                regulation_code: "FPO-CS",
                description: "Subject-specific computer science rules.",
                applicability_scope: "program_specific",
                created_at: "2026-02-01T00:00:00Z",
                updated_at: "2026-12-15T00:00:00Z",
              },
            ],
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.includes("/documents/doc-123/status")) {
        return new Response(
          JSON.stringify({
            document_id: "doc-123",
            study_program_id: "prog-1",
            regulation_id: "reg-2",
            regulation_version_id: "ver-99",
            language: "de",
            document_type: "original",
            processing_status: "completed",
            page_count: 42,
            created_at: "2026-12-01T00:00:00Z",
            updated_at: "2026-12-02T00:00:00Z",
            latest_job: {
              id: "job-1",
              status: "completed",
              job_type: "initial_ingestion",
              attempt_number: 1,
              started_at: "2026-12-01T00:01:00Z",
              completed_at: "2026-12-01T00:02:00Z",
            },
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({ detail: "Source document was not found.", error_code: "DOCUMENT_NOT_FOUND" }),
        { status: 404, headers: { "content-type": "application/json" } },
      );
    });

    render(
      <AuthProvider clientFactory={makeClientFactory(fetchMock)}>
        <MemoryRouter initialEntries={["/programs"]}>
          <AppRoutes />
        </MemoryRouter>
      </AuthProvider>,
    );

    expect(await screen.findByText("Read-Only Student Access")).toBeInTheDocument();
    expect(await screen.findByText("Framework examination rules.")).toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /Fachprüfungsordnung Informatik/i }));
    expect(await screen.findByText("Subject-specific computer science rules.")).toBeInTheDocument();

    await user.type(screen.getByLabelText("Document ID"), "doc-123");
    await user.click(screen.getByRole("button", { name: "Check Status" }));

    expect(await screen.findByText("42")).toBeInTheDocument();
    expect(screen.getByText(/Latest Ingestion Job \(Attempt #1\)/i)).toBeInTheDocument();

    await user.clear(screen.getByLabelText("Document ID"));
    await user.type(screen.getByLabelText("Document ID"), "missing-doc");
    await user.click(screen.getByRole("button", { name: "Check Status" }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("Source document was not found.");
    });
  });

  it("filters regulations by search text and surfaces 403 document status errors", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/session")) {
        return new Response(
          JSON.stringify({
            csrf_token: "csrf-test",
            auth_method: "cookie",
            user: {
              user_id: "u-1",
              global_role: null,
              is_active: true,
              memberships: [
                {
                  study_program_id: "prog-1",
                  institution_id: "inst-1",
                  role: "student",
                  status: "active",
                  expires_at: null,
                },
              ],
            },
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/programs?")) {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: "prog-1",
                institution_id: "inst-1",
                program_code: "CS-MSC",
                title: "Computer Science M.Sc.",
                degree_type: "Master",
                faculty: null,
                default_language: "de",
                corpus_fingerprint: null,
                is_active: true,
                created_at: "2026-01-01T00:00:00Z",
                updated_at: "2026-12-01T00:00:00Z",
              },
            ],
            limit: 50,
            offset: 0,
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/programs/prog-1/regulations")) {
        return new Response(
          JSON.stringify({
            study_program_id: "prog-1",
            as_of_date: "2026-12-22",
            total: 2,
            items: [
              {
                id: "reg-1",
                title: "Rahmenprüfungsordnung",
                regulation_code: "RPO-2023",
                description: "Framework rules.",
                applicability_scope: "institution_wide",
                created_at: "2026-01-01T00:00:00Z",
                updated_at: "2026-12-01T00:00:00Z",
              },
              {
                id: "reg-2",
                title: "Fachprüfungsordnung Informatik",
                regulation_code: "FPO-CS",
                description: "CS rules.",
                applicability_scope: "program_specific",
                created_at: "2026-02-01T00:00:00Z",
                updated_at: "2026-12-15T00:00:00Z",
              },
            ],
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          detail: "Visibility access denied.",
          error_code: "VISIBILITY_FORBIDDEN",
        }),
        { status: 403, headers: { "content-type": "application/json" } },
      );
    });

    render(
      <AuthProvider clientFactory={makeClientFactory(fetchMock)}>
        <MemoryRouter initialEntries={["/programs"]}>
          <AppRoutes />
        </MemoryRouter>
      </AuthProvider>,
    );

    const filterInput = await screen.findByPlaceholderText("Filter by title or code...");
    const user = userEvent.setup();
    await user.type(filterInput, "FPO-CS");

    expect(
      screen.getByRole("button", { name: /Fachprüfungsordnung Informatik/i }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Rahmenprüfungsordnung/i })).not.toBeInTheDocument();

    await user.type(screen.getByLabelText("Document ID"), "restricted-doc");
    await user.click(screen.getByRole("button", { name: "Check Status" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Visibility access denied.");
  });
});
