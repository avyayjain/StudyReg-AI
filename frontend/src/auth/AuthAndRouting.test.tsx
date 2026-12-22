import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { StudyRegApiClient } from "../api/client";
import { AppRoutes } from "../App";
import { AuthProvider } from "./AuthContext";

function makeClientFactory(fetchImpl: typeof fetch) {
  return (options: { getToken: () => string | null; onUnauthorized: () => void }) =>
    new StudyRegApiClient({
      baseUrl: "",
      getToken: options.getToken,
      onUnauthorized: options.onUnauthorized,
      fetchImpl,
    });
}

describe("Authentication and Protected Routing", () => {
  it("redirects unauthenticated users to /sign-in and validates blank token input", async () => {
    const fetchMock = vi.fn<typeof fetch>();
    render(
      <AuthProvider clientFactory={makeClientFactory(fetchMock)}>
        <MemoryRouter initialEntries={["/"]}>
          <AppRoutes />
        </MemoryRouter>
      </AuthProvider>,
    );

    expect(await screen.findByText("Sign in with Institutional Token")).toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /verify session/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/valid Bearer JWT/i);
  });

  it("signs in with a valid token, renders protected overview, navigates, and signs out", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/me")) {
        return new Response(
          JSON.stringify({
            user_id: "11111111-1111-1111-1111-111111111111",
            global_role: null,
            is_active: true,
            memberships: [
              {
                study_program_id: "22222222-2222-2222-2222-222222222222",
                institution_id: "33333333-3333-3333-3333-333333333333",
                role: "student",
                status: "active",
                expires_at: null,
              },
            ],
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.includes("/regulations")) {
        return new Response(
          JSON.stringify({
            study_program_id: "22222222-2222-2222-2222-222222222222",
            as_of_date: "2026-12-22",
            total: 0,
            items: [],
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          items: [
            {
              id: "22222222-2222-2222-2222-222222222222",
              institution_id: "33333333-3333-3333-3333-333333333333",
              program_code: "CS-MSC",
              title: "Computer Science M.Sc.",
              degree_type: "Master",
              faculty: "Engineering",
              default_language: "de",
              corpus_fingerprint: null,
              is_active: true,
              created_at: "2026-12-22T00:00:00Z",
              updated_at: "2026-12-22T00:00:00Z",
            },
          ],
          limit: 50,
          offset: 0,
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

    const user = userEvent.setup();
    await user.type(screen.getByLabelText(/Bearer JWT/i), "valid-jwt-token");
    await user.click(screen.getByRole("button", { name: /verify session/i }));

    expect(await screen.findByRole("heading", { name: "Student Dashboard" })).toBeInTheDocument();
    expect(await screen.findByText("Computer Science M.Sc.")).toBeInTheDocument();

    await user.click(screen.getAllByRole("link", { name: "Q&A Workspace" })[0]);
    expect(
      await screen.findByRole("heading", { name: "Regulation Q&A Workspace" }),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Sign out" }));
    await waitFor(() => {
      expect(screen.getByText("Sign in with Institutional Token")).toBeInTheDocument();
    });
  });
});
