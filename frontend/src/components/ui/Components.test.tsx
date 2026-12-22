import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../../auth/AuthContext";
import { AppShell } from "../layout/AppShell";
import { Alert } from "./Alert";
import { Badge } from "./Badge";
import { Button } from "./Button";
import { Card } from "./Card";
import { Spinner } from "./Spinner";

describe("Shared UI Components and AppShell", () => {
  it("renders Button loading and disabled states", () => {
    render(
      <Button loading variant="primary">
        Save
      </Button>,
    );
    const btn = screen.getByRole("button", { name: "Save" });
    expect(btn).toBeDisabled();
    expect(btn).toHaveAttribute("aria-busy", "true");
  });

  it("renders Alert with accessible alert and status roles", () => {
    render(
      <div>
        <Alert tone="error" title="Error">
          Something failed
        </Alert>
        <Alert tone="info">Informational message</Alert>
      </div>,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Something failed");
    expect(screen.getByRole("status")).toHaveTextContent("Informational message");
  });

  it("renders Card, Badge, and Spinner", () => {
    render(
      <Card title="Card Title" subtitle="Card Subtitle" actions={<Badge tone="info">Active</Badge>}>
        <Spinner label="Loading data" />
      </Card>,
    );
    expect(screen.getByText("Card Title")).toBeInTheDocument();
    expect(screen.getByText("Active")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Loading data");
  });

  it("renders AppShell skip link and toggles mobile navigation", async () => {
    const fetchMock = vi.fn<typeof fetch>();
    render(
      <AuthProvider
        clientFactory={(opts) =>
          ({
            getMe: async () => ({
              user_id: "u-1",
              global_role: null,
              is_active: true,
              memberships: [],
            }),
            ...opts,
          }) as never
        }
      >
        <MemoryRouter>
          <AppShell>
            <div>Main Content Area</div>
          </AppShell>
        </MemoryRouter>
      </AuthProvider>,
    );
    void fetchMock;

    expect(screen.getByText("Skip to main content")).toBeInTheDocument();
    expect(screen.getByText("Main Content Area")).toBeInTheDocument();

    const user = userEvent.setup();
    const toggle = screen.getByRole("button", { name: /toggle navigation menu/i });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByLabelText("Primary mobile navigation")).toBeInTheDocument();
  });
});
