import { getAppEnv } from "../config/env";
import type {
  ApiErrorPayload,
  AuthConfigResponse,
  CitationDetailResponse,
  DocumentProcessingStatusResponse,
  LoginRequest,
  MeResponse,
  ProgramListResponse,
  PublicProgramOption,
  QARequest,
  QAResponse,
  RegisterRequest,
  RegisterResponse,
  RegulationCatalogResponse,
  SessionResponse,
} from "../types/api";

export class ApiError extends Error {
  readonly status: number;
  readonly errorCode: string | null;

  constructor(message: string, status: number, errorCode: string | null = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.errorCode = errorCode;
  }
}

export interface ApiClientOptions {
  baseUrl?: string;
  getToken: () => string | null;
  getCsrfToken?: () => string | null;
  onUnauthorized?: () => void;
  fetchImpl?: typeof fetch;
}

function readCsrfCookie(): string | null {
  try {
    const match = document.cookie.match(/(?:^|;\s*)studyreg_csrf=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : null;
  } catch {
    return null;
  }
}

const MUTATING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export class StudyRegApiClient {
  private readonly baseUrl: string;
  private readonly getToken: () => string | null;
  private readonly getCsrfToken?: () => string | null;
  private readonly onUnauthorized?: () => void;
  private readonly fetchImpl: typeof fetch;

  constructor(options: ApiClientOptions) {
    this.baseUrl = (options.baseUrl ?? getAppEnv().apiBaseUrl).replace(/\/+$/, "");
    this.getToken = options.getToken;
    this.getCsrfToken = options.getCsrfToken;
    this.onUnauthorized = options.onUnauthorized;
    this.fetchImpl = options.fetchImpl ?? ((input, init) => fetch(input, init));
  }

  private async request<T>(
    path: string,
    init: RequestInit = {},
    opts: { skipUnauthorizedHook?: boolean } = {},
  ): Promise<T> {
    const token = this.getToken();
    const method = (init.method ?? "GET").toUpperCase();
    const headers = new Headers(init.headers);
    headers.set("Accept", "application/json");
    if (init.body && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
    if (token) {
      headers.set("Authorization", `Bearer ${token}`);
    } else if (MUTATING_METHODS.has(method)) {
      const csrf = this.getCsrfToken?.() ?? readCsrfCookie();
      if (csrf) {
        headers.set("X-CSRF-Token", csrf);
      }
    }

    let response: Response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}${path}`, {
        ...init,
        headers,
        credentials: "include",
      });
    } catch {
      throw new ApiError("Network error while contacting StudyReg AI API.", 0, "NETWORK_ERROR");
    }

    let payload: unknown = null;
    const contentType = response.headers.get("content-type") ?? "";
    if (contentType.includes("application/json")) {
      try {
        payload = await response.json();
      } catch {
        payload = null;
      }
    }

    if (!response.ok) {
      if (response.status === 401 && !opts.skipUnauthorizedHook) {
        this.onUnauthorized?.();
      }
      const errObj = (payload && typeof payload === "object" ? payload : {}) as ApiErrorPayload;
      let message = `Request failed with status ${response.status}.`;
      if (typeof errObj.detail === "string" && errObj.detail.trim()) {
        message = errObj.detail;
      } else if (Array.isArray(errObj.detail) && errObj.detail.length > 0) {
        const parts = errObj.detail
          .map((item) => {
            if (!item || typeof item !== "object" || typeof item.msg !== "string") return null;
            const loc = Array.isArray(item.loc)
              ? item.loc
                  .filter((seg) => seg !== "body" && seg !== "query" && seg !== "path")
                  .map(String)
                  .join(".")
              : "";
            return loc ? `${loc}: ${item.msg}` : item.msg;
          })
          .filter((part): part is string => Boolean(part));
        if (parts.length > 0) {
          message = parts.join("; ");
        }
      }
      const code = typeof errObj.error_code === "string" ? errObj.error_code : null;
      throw new ApiError(message, response.status, code);
    }

    return payload as T;
  }

  getAuthConfig(): Promise<AuthConfigResponse> {
    return this.request<AuthConfigResponse>(
      "/api/v1/auth/config",
      {},
      { skipUnauthorizedHook: true },
    );
  }

  listRegistrationPrograms(): Promise<PublicProgramOption[]> {
    return this.request<PublicProgramOption[]>(
      "/api/v1/auth/programs",
      {},
      { skipUnauthorizedHook: true },
    );
  }

  register(body: RegisterRequest): Promise<RegisterResponse> {
    return this.request<RegisterResponse>(
      "/api/v1/auth/register",
      { method: "POST", body: JSON.stringify(body) },
      { skipUnauthorizedHook: true },
    );
  }

  login(body: LoginRequest): Promise<SessionResponse> {
    return this.request<SessionResponse>(
      "/api/v1/auth/login",
      { method: "POST", body: JSON.stringify(body) },
      { skipUnauthorizedHook: true },
    );
  }

  getSession(): Promise<SessionResponse> {
    return this.request<SessionResponse>(
      "/api/v1/auth/session",
      {},
      { skipUnauthorizedHook: true },
    );
  }

  logout(): Promise<{ status: string }> {
    return this.request<{ status: string }>(
      "/api/v1/auth/logout",
      { method: "POST" },
      { skipUnauthorizedHook: true },
    );
  }

  getMe(): Promise<MeResponse> {
    return this.request<MeResponse>("/api/v1/me");
  }

  listPrograms(params?: {
    institution_id?: string;
    limit?: number;
    offset?: number;
  }): Promise<ProgramListResponse> {
    const search = new URLSearchParams();
    if (params?.institution_id) search.set("institution_id", params.institution_id);
    if (params?.limit !== undefined) search.set("limit", String(params.limit));
    if (params?.offset !== undefined) search.set("offset", String(params.offset));
    const qs = search.toString();
    return this.request<ProgramListResponse>(`/api/v1/programs${qs ? `?${qs}` : ""}`);
  }

  listProgramRegulations(
    programId: string,
    params?: { as_of_date?: string },
  ): Promise<RegulationCatalogResponse> {
    const search = new URLSearchParams();
    if (params?.as_of_date) search.set("as_of_date", params.as_of_date);
    const qs = search.toString();
    return this.request<RegulationCatalogResponse>(
      `/api/v1/programs/${encodeURIComponent(programId)}/regulations${qs ? `?${qs}` : ""}`,
    );
  }

  getDocumentStatus(
    programId: string,
    documentId: string,
  ): Promise<DocumentProcessingStatusResponse> {
    return this.request<DocumentProcessingStatusResponse>(
      `/api/v1/programs/${encodeURIComponent(programId)}/documents/${encodeURIComponent(documentId)}/status`,
    );
  }

  askProgramQuestion(programId: string, body: QARequest): Promise<QAResponse> {
    return this.request<QAResponse>(
      `/api/v1/programs/${encodeURIComponent(programId)}/qa`,
      {
        method: "POST",
        body: JSON.stringify(body),
      },
    );
  }

  getCitationDetail(chunkId: string, programId: string): Promise<CitationDetailResponse> {
    const qs = new URLSearchParams({ program_id: programId }).toString();
    return this.request<CitationDetailResponse>(
      `/api/v1/citations/${encodeURIComponent(chunkId)}?${qs}`,
    );
  }

  async fetchAuthorizedBlobUrl(relativePath: string): Promise<string> {
    const token = this.getToken();
    const headers = new Headers();
    if (token) {
      headers.set("Authorization", `Bearer ${token}`);
    }
    const response = await this.fetchImpl(`${this.baseUrl}${relativePath}`, {
      headers,
      credentials: "include",
    });
    if (!response.ok) {
      if (response.status === 401) {
        this.onUnauthorized?.();
      }
      throw new ApiError(`Preview request failed with status ${response.status}.`, response.status);
    }
    const blob = await response.blob();
    return URL.createObjectURL(blob);
  }
}
