import type {
  ApplicabilityScope,
  DocumentType,
  IngestionJobStatus,
  ProcessingStatus,
} from "../types/api";

export type BadgeTone = "neutral" | "info" | "success" | "warning" | "danger";

export function formatDate(isoOrDate: string | null | undefined): string {
  if (!isoOrDate) return "—";
  const parsed = new Date(isoOrDate);
  if (Number.isNaN(parsed.getTime())) return isoOrDate;
  return parsed.toLocaleDateString("en-GB", {
    year: "numeric",
    month: "short",
    day: "2-digit",
  });
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleString("en-GB", {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function getProcessingStatusTone(status: ProcessingStatus): BadgeTone {
  switch (status) {
    case "completed":
      return "success";
    case "processing":
    case "pending":
      return "info";
    case "partial":
    case "degraded":
      return "warning";
    case "failed":
      return "danger";
  }
}

export function getJobStatusTone(status: IngestionJobStatus): BadgeTone {
  switch (status) {
    case "completed":
      return "success";
    case "processing":
    case "pending":
      return "info";
    case "failed":
      return "danger";
  }
}

export function formatApplicabilityScope(scope: ApplicabilityScope): string {
  switch (scope) {
    case "program_specific":
      return "Program-specific";
    case "shared":
      return "Shared across programs";
    case "institution_wide":
      return "Institution-wide";
  }
}

export function formatDocumentType(docType: DocumentType): string {
  switch (docType) {
    case "original":
      return "Original";
    case "translation":
      return "Translation";
    case "appendix":
      return "Appendix";
    case "supplementary":
      return "Supplementary";
  }
}

export interface AbstentionDisplayInfo {
  title: string;
  description: string;
  tone: "warning" | "error";
}

export function getAbstentionInfo(reason: string | null | undefined): AbstentionDisplayInfo {
  switch (reason) {
    case "insufficient_evidence":
      return {
        title: "Insufficient Regulation Evidence",
        description:
          "No sufficiently grounded passage was found in the authorized regulations for this program.",
        tone: "warning",
      };
    case "conflicting_evidence":
      return {
        title: "Conflicting Regulation Evidence Detected",
        description:
          "Retrieved regulation passages contain potentially conflicting rules. Please review the official documents or contact your program advisor.",
        tone: "warning",
      };
    case "retrieval_failed":
      return {
        title: "Regulation Retrieval Unavailable",
        description:
          "The retrieval service could not complete this search. Please try again shortly.",
        tone: "error",
      };
    case "generation_unavailable":
      return {
        title: "Answer Generation Model Unavailable",
        description:
          "The language model provider is currently unavailable, so no answer was generated.",
        tone: "error",
      };
    case "malformed_provider_output":
    case "ungrounded_generation":
      return {
        title: "Answer Verification Failed (Safe Abstention)",
        description:
          "The generated response could not be verified against the retrieved regulation excerpts and was withheld.",
        tone: "warning",
      };
    default:
      return {
        title: "Safe Abstention",
        description:
          "StudyReg AI abstained from answering because a grounded, verified answer could not be guaranteed.",
        tone: "warning",
      };
  }
}
