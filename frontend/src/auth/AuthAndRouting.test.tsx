import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { StudyRegApiClient } from "../api/client";
import { AppRoutes } from "../App";
import { AuthProvider } from "./AuthContext";

function makeClientFactory(fetchImpl: typeof fetch) {
  return (options: {
    getToken: () => string | null;
    getCsrfToken: () => string | null;
    onUnauthorized: () => void;
  }) =>
    new StudyRegApiClient({
      baseUrl: "",
      getToken: options.getToken,
      getCsrfToken: options.getCsrfToken,
      onUnauthorized: options.onUnauthorized,
      fetchImpl,
    });
}

const SAMPLE_USER = {
  user_id: "11111111-1111-1111-1111-111111111111",
  global_role: null,
  is_active: true,
  full_name: "Ada Student",
  email_verified: false,
  memberships: [
    {
      study_program_id: "22222222-2222-2222-2222-222222222222",
      institution_id: "33333333-3333-3333-3333-333333333333",
      role: "student",
      status: "active",
      expires_at: null,
    },
  ],
};

describe("Authentication and Protected Routing", () => {
  it("redirects unauthenticated users to /sign-in and validates email/password input", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input);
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
      return new Response(JSON.stringify({ detail: "Not authenticated." }), {
        status: 401,
        headers: { "content-type": "application/json" },
      });
    });

    render(
      <AuthProvider clientFactory={makeClientFactory(fetchMock)}>
        <MemoryRouter initialEntries={["/"]}>
          <AppRoutes />
        </MemoryRouter>
      </AuthProvider>,
    );

    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByLabelText(/Bearer JWT/i)).not.toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/valid email address/i);

    await user.type(screen.getByLabelText("Email address"), "ada@htw-berlin.de");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/enter your password/i);

    // Password visibility toggle
    const pwInput = screen.getByLabelText("Password");
    expect(pwInput).toHaveAttribute("type", "password");
    await user.click(screen.getByRole("button", { name: "Show password" }));
    expect(pwInput).toHaveAttribute("type", "text");
  });

  it("logs in via cookie session, persists across bootstrap, shows dashboard, and logs out", async () => {
    let signedIn = false;
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input);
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
      if (url.endsWith("/api/v1/auth/login")) {
        signedIn = true;
        return new Response(
          JSON.stringify({ user: SAMPLE_USER, csrf_token: "csrf-123", auth_method: "cookie" }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/auth/session")) {
        return signedIn
          ? new Response(
              JSON.stringify({ user: SAMPLE_USER, csrf_token: "csrf-123", auth_method: "cookie" }),
              { status: 200, headers: { "content-type": "application/json" } },
            )
          : new Response(JSON.stringify({ detail: "Not authenticated." }), {
              status: 401,
              headers: { "content-type": "application/json" },
            });
      }
      if (url.endsWith("/api/v1/auth/logout")) {
        signedIn = false;
        return new Response(JSON.stringify({ status: "signed_out" }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      if (url.includes("/regulations")) {
        return new Response(
          JSON.stringify({
            study_program_id: "22222222-2222-2222-2222-222222222222",
            as_of_date: "2026-12-30",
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
              program_code: "MPMD",
              title: "Project Management and Data Science",
              degree_type: "Master",
              faculty: "Business",
              default_language: "de",
              corpus_fingerprint: null,
              is_active: true,
              created_at: "2026-12-30T00:00:00Z",
              updated_at: "2026-12-30T00:00:00Z",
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
    await user.type(await screen.findByLabelText("Email address"), "ada@htw-berlin.de");
    await user.type(screen.getByLabelText("Password"), "SecurePass123!");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("heading", { name: "Student Dashboard" })).toBeInTheDocument();
    expect(await screen.findByText("Project Management and Data Science")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Sign out" }));
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    });
  });

  it("validates registration form and displays success message after registering", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input);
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
      if (url.endsWith("/api/v1/auth/programs")) {
        return new Response(
          JSON.stringify([
            {
              id: "22222222-2222-2222-2222-222222222222",
              program_code: "MPMD",
              title: "Project Management and Data Science",
              degree_type: "Master",
            },
          ]),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/auth/register")) {
        return new Response(
          JSON.stringify({
            status: "registered",
            email_verified: false,
            verification_status: "pending_no_smtp",
            message: "Account created successfully.",
          }),
          { status: 201, headers: { "content-type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ detail: "Not authenticated." }), {
        status: 401,
        headers: { "content-type": "application/json" },
      });
    });

    render(
      <AuthProvider clientFactory={makeClientFactory(fetchMock)}>
        <MemoryRouter initialEntries={["/register"]}>
          <AppRoutes />
        </MemoryRouter>
      </AuthProvider>,
    );

    const user = userEvent.setup();
    expect(await screen.findByRole("heading", { name: "Register" })).toBeInTheDocument();

    await user.type(screen.getByLabelText("Full name"), "Ada Student");
    await user.type(screen.getByLabelText("Institutional email"), "ada@htw-berlin.de");
    await user.type(screen.getByLabelText("Password"), "weak");
    await user.type(screen.getByLabelText("Confirm password"), "weak");
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/at least 10 characters/i);

    await user.clear(screen.getByLabelText("Password"));
    await user.clear(screen.getByLabelText("Confirm password"));
    await user.type(screen.getByLabelText("Password"), "StrongPass2026!");
    await user.type(screen.getByLabelText("Confirm password"), "StrongPass2026!");
    await user.click(screen.getByRole("button", { name: "Create account" }));

    expect(await screen.findByText("Account created")).toBeInTheDocument();
  });

  it("displays generic backend error on failed login", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input);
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
      if (url.endsWith("/api/v1/auth/login")) {
        return new Response(JSON.stringify({ detail: "Invalid email or password." }), {
          status: 401,
          headers: { "content-type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ detail: "Not authenticated." }), {
        status: 401,
        headers: { "content-type": "application/json" },
      });
    });

    render(
      <AuthProvider clientFactory={makeClientFactory(fetchMock)}>
        <MemoryRouter initialEntries={["/sign-in"]}>
          <AppRoutes />
        </MemoryRouter>
      </AuthProvider>,
    );

    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Email address"), "ada@htw-berlin.de");
    await user.type(screen.getByLabelText("Password"), "WrongPass123!");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid email or password.");
  });
});
