import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { VisualCitationViewer } from "./VisualCitationViewer";
import type { CitationDetailResponse } from "../../types/api";

const BASE_CITATION: CitationDetailResponse = {
  chunk_id: "chunk-1",
  study_program_id: "prog-1",
  regulation_id: "reg-1",
  regulation_title: "Prüfungsordnung Informatik",
  regulation_code: "PO-CS",
  regulation_version_id: "ver-1",
  version_label: "2026.1",
  source_document_id: "doc-1",
  page_start: 14,
  page_end: 14,
  section_id: "sec-1",
  section_path: "§ 14 Masterarbeit",
  cited_text: "Die Bearbeitungszeit beträgt sechs Monate.",
  language: "de",
  coordinate_system: "pdf_points_top_left",
  bounding_boxes: [
    {
      page_number: 14,
      x0: 50,
      y0: 100,
      x1: 450,
      y1: 140,
      coordinate_system: "pdf_points_top_left",
      element_type: "paragraph",
      element_id: "para-1",
    },
    {
      page_number: 14,
      x0: 50,
      y0: 160,
      x1: 450,
      y1: 220,
      coordinate_system: "pdf_points_top_left",
      element_type: "table",
      element_id: "tbl-1",
    },
  ],
  page_dimensions: [
    {
      page_number: 14,
      width_points: 595,
      height_points: 842,
      rotation_degrees: 0,
    },
  ],
  preview_available: true,
  preview_url: "/api/v1/programs/prog-1/documents/doc-1/pages/14/preview",
};

describe("VisualCitationViewer", () => {
  it("renders preview image with scaled multi-region SVG highlight overlay", () => {
    const { container } = render(
      <VisualCitationViewer
        citation={BASE_CITATION}
        previewImageUrl="blob:http://localhost/preview-14"
        previewError={null}
      />,
    );

    expect(screen.getByText("Prüfungsordnung Informatik")).toBeInTheDocument();
    expect(screen.getByText("Version 2026.1")).toBeInTheDocument();
    expect(screen.getByText("Section: § 14 Masterarbeit")).toBeInTheDocument();
    expect(
      screen.getByAltText("PDF page 14 preview for Prüfungsordnung Informatik"),
    ).toBeInTheDocument();

    const rects = container.querySelectorAll("svg rect");
    expect(rects).toHaveLength(2);
    expect(rects[0]?.getAttribute("x")).toBe("50");
    expect(rects[0]?.getAttribute("y")).toBe("100");
  });

  it("falls back gracefully when bounding boxes or preview are unavailable", () => {
    render(
      <VisualCitationViewer
        citation={{
          ...BASE_CITATION,
          bounding_boxes: [],
          preview_available: false,
          preview_url: null,
        }}
        previewImageUrl={null}
        previewError={null}
      />,
    );

    expect(screen.getByText("Text Citation Only")).toBeInTheDocument();
    expect(screen.getByText("Die Bearbeitungszeit beträgt sechs Monate.")).toBeInTheDocument();
  });
});
