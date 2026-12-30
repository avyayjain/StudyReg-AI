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

describe("QAWorkspacePage — Bilingual Q&A, Citations, and Abstention", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
  });

  it("supports German and English Q&A, renders clickable citations, and navigates to document evidence", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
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
            total: 1,
            items: [
              {
                id: "reg-1",
                title: "Prüfungsordnung Informatik M.Sc.",
                regulation_code: "PO-CS",
                description: "Exam regulations.",
                applicability_scope: "program_specific",
                created_at: "2026-01-01T00:00:00Z",
                updated_at: "2026-12-01T00:00:00Z",
              },
            ],
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.includes("/documents/doc-de-1/status")) {
        return new Response(
          JSON.stringify({
            document_id: "doc-de-1",
            study_program_id: "prog-1",
            regulation_id: "reg-1",
            regulation_version_id: "ver-1",
            language: "de",
            document_type: "original",
            processing_status: "completed",
            page_count: 18,
            created_at: "2026-12-01T00:00:00Z",
            updated_at: "2026-12-01T00:00:00Z",
            latest_job: null,
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/programs/prog-1/qa")) {
        const body = JSON.parse(String(init?.body ?? "{}")) as { question?: string };
        if (body.question?.includes("Frist")) {
          return new Response(
            JSON.stringify({
              status: "answered",
              abstained: false,
              abstention_reason: null,
              answer: "Die Bearbeitungszeit beträgt sechs Monate gemäß § 14 Abs. 2.",
              citations: [
                {
                  chunk_id: "chunk-1",
                  source_document_id: "doc-de-1",
                  regulation_id: "reg-1",
                  regulation_version_id: "ver-1",
                  section_id: null,
                  page_start: 12,
                  page_end: 12,
                  language: "de",
                  excerpt: "§ 14 Abs. 2: Die Bearbeitungszeit der Masterarbeit beträgt 6 Monate.",
                  rrf_score: 0.032,
                  rerank_score: 0.91,
                },
              ],
              reranked: true,
              retrieval_fallback_reason: null,
              provider_id: "mock",
              model_id: "mock-model",
            }),
            { status: 200, headers: { "content-type": "application/json" } },
          );
        }
        return new Response(
          JSON.stringify({
            status: "abstained",
            abstained: true,
            abstention_reason: "conflicting_evidence",
            answer: "Retrieved sections contain conflicting credit thresholds.",
            citations: [],
            reranked: false,
            retrieval_fallback_reason: "reranker_timeout",
            provider_id: "mock",
            model_id: "mock-model",
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ detail: "Not found" }), { status: 404 });
    });

    render(
      <AuthProvider clientFactory={makeClientFactory(fetchMock)}>
        <MemoryRouter initialEntries={["/qa"]}>
          <AppRoutes />
        </MemoryRouter>
      </AuthProvider>,
    );

    const user = userEvent.setup();
    const input = await screen.findByLabelText(/Your Question/i);

    await user.type(input, "Welche Frist gilt für die Masterarbeit?");
    await user.click(screen.getByRole("button", { name: "Submit Question" }));

    expect(
      await screen.findByText(/Die Bearbeitungszeit beträgt sechs Monate/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/§ 14 Abs\. 2: Die Bearbeitungszeit/i)).toBeInTheDocument();
    expect(screen.getByText("DE · Page 12")).toBeInTheDocument();

    // Test English question triggering conflicting_evidence abstention + fallback notice
    await user.type(input, "How many ECTS credits are required?");
    await user.click(screen.getByRole("button", { name: "Submit Question" }));

    expect(
      await screen.findByText("Conflicting Regulation Evidence Detected"),
    ).toBeInTheDocument();
    expect(screen.getByText(/reranker_timeout/i)).toBeInTheDocument();

    // Click citation link from the first answer to inspect document evidence
    await user.click(screen.getByRole("link", { name: /Inspect Regulation & Document Status/i }));
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { name: /Programs & Regulation Explorer/i }),
      ).toBeInTheDocument();
    });
    expect(await screen.findByText("18")).toBeInTheDocument();
  });

  it("displays API error alert when Q&A request fails", async () => {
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
              memberships: [],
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
                default_language: "en",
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
      if (url.includes("/regulations")) {
        return new Response(
          JSON.stringify({
            study_program_id: "prog-1",
            as_of_date: "2026-12-22",
            total: 0,
            items: [],
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({ detail: "Forbidden.", error_code: "PROGRAM_ACCESS_DENIED" }),
        { status: 403, headers: { "content-type": "application/json" } },
      );
    });

    render(
      <AuthProvider clientFactory={makeClientFactory(fetchMock)}>
        <MemoryRouter initialEntries={["/qa"]}>
          <AppRoutes />
        </MemoryRouter>
      </AuthProvider>,
    );

    const user = userEvent.setup();
    await user.type(await screen.findByLabelText(/Your Question/i), "Can I retake this exam?");
    await user.click(screen.getByRole("button", { name: "Submit Question" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Forbidden. (PROGRAM_ACCESS_DENIED)",
    );
  });

  it("validates short questions, sends optional filters, and renders insufficient_evidence and generation_unavailable", async () => {
    const capturedBodies: Array<Record<string, unknown>> = [];
    let callIndex = 0;

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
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
                default_language: "en",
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
      if (url.includes("/regulations")) {
        return new Response(
          JSON.stringify({
            study_program_id: "prog-1",
            as_of_date: "2026-12-22",
            total: 0,
            items: [],
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/auth/config")) {
        return new Response(
          JSON.stringify({
            local_auth_enabled: true,
            oidc_enabled: false,
            email_verification_enabled: false,
            password_reset_enabled: false,
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      capturedBodies.push(JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>);
      callIndex += 1;
      const reason = callIndex === 1 ? "insufficient_evidence" : "generation_unavailable";
      return new Response(
        JSON.stringify({
          status: "abstained",
          abstained: true,
          abstention_reason: reason,
          answer: `Abstained due to ${reason}.`,
          citations: [],
          reranked: false,
          retrieval_fallback_reason: null,
          provider_id: null,
          model_id: null,
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    });

    render(
      <AuthProvider clientFactory={makeClientFactory(fetchMock)}>
        <MemoryRouter initialEntries={["/qa"]}>
          <AppRoutes />
        </MemoryRouter>
      </AuthProvider>,
    );

    const user = userEvent.setup();
    const input = await screen.findByLabelText(/Your Question/i);

    await user.type(input, "hi");
    await user.click(screen.getByRole("button", { name: "Submit Question" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /at least 3 non-whitespace characters/i,
    );

    await user.clear(input);
    await user.type(screen.getByLabelText(/Effective Date/i), "2026-12-22");
    await user.type(
      screen.getByLabelText(/Version UUID/i),
      "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    );
    await user.type(input, "What is the grading scale?");
    await user.click(screen.getByRole("button", { name: "Submit Question" }));

    expect(await screen.findByText("Insufficient Regulation Evidence")).toBeInTheDocument();
    expect(capturedBodies[0]).toEqual({
      question: "What is the grading scale?",
      effective_on: "2026-12-22",
      regulation_version_id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    });

    await user.type(input, "Can I extend my thesis?");
    await user.click(screen.getByRole("button", { name: "Submit Question" }));

    expect(await screen.findByText("Answer Generation Model Unavailable")).toBeInTheDocument();
  });
});
