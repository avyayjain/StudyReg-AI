/** TypeScript models aligned strictly with backend Pydantic schemas. */

export type GlobalRole = "platform_admin";
export type ProgramMembershipRole = "student" | "faculty" | "program_coordinator";
export type MembershipStatus = "active" | "suspended" | "expired" | "revoked";
export type ApplicabilityScope = "program_specific" | "shared" | "institution_wide";
export type DocumentType = "original" | "translation" | "appendix" | "supplementary";
export type ProcessingStatus =
  | "pending"
  | "processing"
  | "completed"
  | "partial"
  | "degraded"
  | "failed";
export type IngestionJobStatus = "pending" | "processing" | "completed" | "failed";
export type IngestionJobType = "initial_ingestion" | "reingestion" | "preview_repair";
export type QAStatus = "answered" | "abstained";

export interface MeMembershipItem {
  study_program_id: string;
  institution_id: string;
  role: ProgramMembershipRole;
  status: MembershipStatus;
  expires_at: string | null;
}

export interface MeResponse {
  user_id: string;
  global_role: GlobalRole | null;
  is_active: boolean;
  memberships: MeMembershipItem[];
  full_name?: string | null;
  email_verified?: boolean;
}

export interface AuthConfigResponse {
  local_auth_enabled: boolean;
  oidc_enabled: boolean;
  email_verification_enabled: boolean;
  password_reset_enabled: boolean;
}

export interface PublicProgramOption {
  id: string;
  program_code: string;
  title: string;
  degree_type: string;
}

export interface RegisterRequest {
  full_name: string;
  email: string;
  password: string;
  confirm_password: string;
  program_id?: string | null;
  accept_terms: boolean;
}

export interface RegisterResponse {
  status: string;
  email_verified: boolean;
  verification_status: string;
  message: string;
}

export interface LoginRequest {
  email: string;
  password: string;
  remember_me?: boolean;
}

export interface SessionResponse {
  user: MeResponse;
  csrf_token: string;
  auth_method: string;
}

export interface ProgramSummaryResponse {
  id: string;
  institution_id: string;
  program_code: string;
  title: string;
  degree_type: string;
  faculty: string | null;
  default_language: string;
  corpus_fingerprint: string | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface ProgramListResponse {
  items: ProgramSummaryResponse[];
  limit: number;
  offset: number;
}

export interface RegulationCatalogItemResponse {
  id: string;
  title: string;
  regulation_code: string | null;
  description: string | null;
  applicability_scope: ApplicabilityScope;
  created_at: string;
  updated_at: string;
}

export interface RegulationCatalogResponse {
  study_program_id: string;
  as_of_date: string;
  total: number;
  items: RegulationCatalogItemResponse[];
}

export interface IngestionJobStatusResponse {
  id: string;
  status: IngestionJobStatus;
  job_type: IngestionJobType;
  attempt_number: number;
  started_at: string | null;
  completed_at: string | null;
}

export interface DocumentProcessingStatusResponse {
  document_id: string;
  study_program_id: string;
  regulation_id: string;
  regulation_version_id: string;
  language: string;
  document_type: DocumentType;
  processing_status: ProcessingStatus;
  page_count: number | null;
  created_at: string;
  updated_at: string;
  latest_job: IngestionJobStatusResponse | null;
}

export interface QARequest {
  question: string;
  regulation_version_id?: string | null;
  effective_on?: string | null;
}

export interface QACitationResponse {
  chunk_id: string;
  source_document_id: string;
  regulation_id: string;
  regulation_version_id: string;
  section_id: string | null;
  page_start: number;
  page_end: number;
  language: string;
  excerpt: string;
  rrf_score: number;
  rerank_score: number | null;
}

export interface QAResponse {
  status: QAStatus;
  abstained: boolean;
  abstention_reason: string | null;
  answer: string;
  citations: QACitationResponse[];
  reranked: boolean;
  retrieval_fallback_reason: string | null;
  provider_id: string | null;
  model_id: string | null;
  multi_regulation_used?: boolean;
  regulations_consulted_count?: number;
  cross_reference_hops?: number;
  unresolved_references?: string[];
  inaccessible_references?: string[];
  conflicting_provisions?: boolean;
  conflict_detail?: string | null;
}

export interface CitationBoundingBoxResponse {
  page_number: number;
  x0: number;
  y0: number;
  x1: number;
  y1: number;
  coordinate_system: string;
  element_type: string;
  element_id: string | null;
}

export interface CitationPageDimensionResponse {
  page_number: number;
  width_points: number | null;
  height_points: number | null;
  rotation_degrees: number;
}

export interface CitationDetailResponse {
  chunk_id: string;
  study_program_id: string;
  regulation_id: string;
  regulation_title: string;
  regulation_code: string | null;
  regulation_version_id: string;
  version_label: string;
  source_document_id: string;
  page_start: number;
  page_end: number;
  section_id: string | null;
  section_path: string | null;
  cited_text: string;
  language: string;
  coordinate_system: string;
  bounding_boxes: CitationBoundingBoxResponse[];
  page_dimensions: CitationPageDimensionResponse[];
  preview_available: boolean;
  preview_url: string | null;
}

export interface FastApiValidationDetailItem {
  loc?: Array<string | number>;
  msg?: string;
  type?: string;
}

export interface ApiErrorPayload {
  detail?: string | FastApiValidationDetailItem[];
  error_code?: string;
}
