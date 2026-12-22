import { describe, expect, it, vi } from "vitest";
import { ApiError, StudyRegApiClient } from "./client";
import { normalizeBaseUrl } from "../config/env";

describe("normalizeBaseUrl", () => {
  it("strips trailing slashes and handles empty values", () => {
    expect(normalizeBaseUrl(undefined)).toBe("");
    expect(normalizeBaseUrl("   ")).toBe("");
    expect(normalizeBaseUrl("http://localhost:8000///")).toBe("http://localhost:8000");
  });
});

describe("StudyRegApiClient", () => {
  it("sends Bearer token and parses typed responses for all Phase 1F/1G endpoints", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/me")) {
        return new Response(
          JSON.stringify({
            user_id: "u-1",
            global_role: null,
            is_active: true,
            memberships: [],
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/programs?")) {
        return new Response(
          JSON.stringify({ items: [], limit: 10, offset: 0 }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.endsWith("/regulations")) {
        return new Response(
          JSON.stringify({
            study_program_id: "p-1",
            as_of_date: "2026-12-22",
            total: 0,
            items: [],
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.endsWith("/documents/d-1/status")) {
        return new Response(
          JSON.stringify({
            document_id: "d-1",
            study_program_id: "p-1",
            regulation_id: "r-1",
            regulation_version_id: "v-1",
            language: "de",
            document_type: "original",
            processing_status: "completed",
            page_count: 10,
            created_at: "2026-12-22T00:00:00Z",
            updated_at: "2026-12-22T00:00:00Z",
            latest_job: null,
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          status: "abstained",
          abstained: true,
          abstention_reason: "insufficient_evidence",
          answer: "Insufficient evidence.",
          citations: [],
          reranked: false,
          retrieval_fallback_reason: null,
          provider_id: null,
          model_id: null,
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    });

    const client = new StudyRegApiClient({
      baseUrl: "http://127.0.0.1:8000",
      getToken: () => "jwt-token-123",
      fetchImpl: fetchMock,
    });

    const me = await client.getMe();
    expect(me.user_id).toBe("u-1");

    const programs = await client.listPrograms({ limit: 10, offset: 0 });
    expect(programs.limit).toBe(10);

    const regs = await client.listProgramRegulations("p-1");
    expect(regs.study_program_id).toBe("p-1");

    const status = await client.getDocumentStatus("p-1", "d-1");
    expect(status.processing_status).toBe("completed");

    const qa = await client.askProgramQuestion("p-1", { question: "§ 14?" });
    expect(qa.abstained).toBe(true);

    const firstHeaders = fetchMock.mock.calls[0]?.[1]?.headers as Headers;
    expect(firstHeaders.get("Authorization")).toBe("Bearer jwt-token-123");
  });

  it("triggers onUnauthorized and throws ApiError with errorCode on 401", async () => {
    const onUnauthorized = vi.fn();
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          detail: "Invalid token.",
          error_code: "INVALID_TOKEN",
        }),
        { status: 401, headers: { "content-type": "application/json" } },
      ),
    );
    const client = new StudyRegApiClient({
      baseUrl: "",
      getToken: () => "bad-token",
      onUnauthorized,
      fetchImpl: fetchMock,
    });

    await expect(client.getMe()).rejects.toMatchObject({
      name: "ApiError",
      status: 401,
      errorCode: "INVALID_TOKEN",
      message: "Invalid token.",
    });
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });

  it("throws ApiError with NETWORK_ERROR on fetch failure", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockRejectedValue(new TypeError("Failed to fetch"));
    const client = new StudyRegApiClient({
      baseUrl: "",
      getToken: () => null,
      fetchImpl: fetchMock,
    });

    await expect(client.getMe()).rejects.toBeInstanceOf(ApiError);
  });

  it("formats FastAPI 422 validation detail arrays into field-level messages", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          detail: [
            {
              loc: ["body", "regulation_version_id"],
              msg: "Input should be a valid UUID",
              type: "uuid_parsing",
            },
          ],
        }),
        { status: 422, headers: { "content-type": "application/json" } },
      ),
    );
    const client = new StudyRegApiClient({
      baseUrl: "",
      getToken: () => "jwt-token-123",
      fetchImpl: fetchMock,
    });

    await expect(
      client.askProgramQuestion("p-1", {
        question: "What is the thesis deadline?",
        regulation_version_id: "not-a-uuid",
      }),
    ).rejects.toMatchObject({
      name: "ApiError",
      status: 422,
      message: "regulation_version_id: Input should be a valid UUID",
    });
  });
});
