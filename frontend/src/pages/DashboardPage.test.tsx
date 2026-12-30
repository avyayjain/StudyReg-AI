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

describe("DashboardPage", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
  });

  it("loads user profile, switches between programs, and displays regulations", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/session")) {
        return new Response(
          JSON.stringify({
            csrf_token: "csrf-test",
            auth_method: "cookie",
            user: {
              user_id: "11111111-1111-1111-1111-111111111111",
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
                created_at: "2026-12-01T00:00:00Z",
                updated_at: "2026-12-20T00:00:00Z",
              },
              {
                id: "prog-2",
                institution_id: "inst-1",
                program_code: "DS-MSC",
                title: "Data Science M.Sc.",
                degree_type: "Master",
                faculty: "Mathematics",
                default_language: "en",
                corpus_fingerprint: null,
                is_active: true,
                created_at: "2026-12-01T00:00:00Z",
                updated_at: "2026-12-20T00:00:00Z",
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
                regulation_code: "PO-CS-2024",
                description: "General examination regulations for Computer Science.",
                applicability_scope: "program_specific",
                created_at: "2026-01-01T00:00:00Z",
                updated_at: "2026-12-10T00:00:00Z",
              },
            ],
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          study_program_id: "prog-2",
          as_of_date: "2026-12-22",
          total: 0,
          items: [],
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    });

    render(
      <AuthProvider clientFactory={makeClientFactory(fetchMock)}>
        <MemoryRouter initialEntries={["/"]}>
          <AppRoutes />
        </MemoryRouter>
      </AuthProvider>,
    );

    expect(await screen.findByText("Prüfungsordnung Informatik M.Sc.")).toBeInTheDocument();
    expect(screen.getByText("PO-CS-2024")).toBeInTheDocument();
    expect(screen.getByText("11111111-1111-1111-1111-111111111111")).toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /Data Science M\.Sc\./i }));

    await waitFor(() => {
      expect(screen.getByText("No regulations available")).toBeInTheDocument();
    });
  });

  it("displays an error alert when programs fail to load", async () => {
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
      return new Response(
        JSON.stringify({ detail: "Programs service unavailable.", error_code: "SERVICE_DOWN" }),
        { status: 503, headers: { "content-type": "application/json" } },
      );
    });

    render(
      <AuthProvider clientFactory={makeClientFactory(fetchMock)}>
        <MemoryRouter initialEntries={["/"]}>
          <AppRoutes />
        </MemoryRouter>
      </AuthProvider>,
    );

    expect(await screen.findByRole("alert")).toHaveTextContent("Programs service unavailable.");
  });

  it("displays an empty state when no study programs are assigned", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/auth/session")) {
        return new Response(
          JSON.stringify({
            csrf_token: "csrf-test",
            auth_method: "cookie",
            user: {
              user_id: "u-empty",
              global_role: null,
              is_active: true,
              memberships: [],
            },
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({ items: [], limit: 50, offset: 0 }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    });

    render(
      <AuthProvider clientFactory={makeClientFactory(fetchMock)}>
        <MemoryRouter initialEntries={["/"]}>
          <AppRoutes />
        </MemoryRouter>
      </AuthProvider>,
    );

    expect(await screen.findByText("No study programs assigned")).toBeInTheDocument();
  });
});
