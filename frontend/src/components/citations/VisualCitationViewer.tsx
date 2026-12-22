import { Alert } from "../ui/Alert";
import { Badge } from "../ui/Badge";
import type { CitationBoundingBoxResponse, CitationDetailResponse } from "../../types/api";

export interface VisualCitationViewerProps {
  citation: CitationDetailResponse;
  previewImageUrl: string | null;
  previewError: string | null;
}

function transformBoxForRotation(
  box: CitationBoundingBoxResponse,
  width: number,
  height: number,
  rotation: number,
): { x: number; y: number; w: number; h: number } {
  const bw = Math.max(1, box.x1 - box.x0);
  const bh = Math.max(1, box.y1 - box.y0);
  switch (rotation) {
    case 90:
      return { x: height - box.y1, y: box.x0, w: bh, h: bw };
    case 180:
      return { x: width - box.x1, y: height - box.y1, w: bw, h: bh };
    case 270:
      return { x: box.y0, y: width - box.x1, w: bh, h: bw };
    default:
      return { x: box.x0, y: box.y0, w: bw, h: bh };
  }
}

export function VisualCitationViewer({
  citation,
  previewImageUrl,
  previewError,
}: VisualCitationViewerProps) {
  const pageDim =
    citation.page_dimensions.find((d) => d.page_number === citation.page_start) ??
    citation.page_dimensions[0];

  const rawWidth = pageDim?.width_points ?? 595;
  const rawHeight = pageDim?.height_points ?? 842;
  const rotation = pageDim?.rotation_degrees ?? 0;

  const viewWidth = rotation === 90 || rotation === 270 ? rawHeight : rawWidth;
  const viewHeight = rotation === 90 || rotation === 270 ? rawWidth : rawHeight;

  const pageBoxes = citation.bounding_boxes.filter(
    (b) => b.page_number === citation.page_start,
  );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone="info">{citation.regulation_title}</Badge>
        {citation.regulation_code && <Badge tone="neutral">{citation.regulation_code}</Badge>}
        <Badge tone="neutral">Version {citation.version_label}</Badge>
        <Badge tone="neutral">
          Page {citation.page_start}
          {citation.page_end !== citation.page_start ? `–${citation.page_end}` : ""}
        </Badge>
      </div>

      {citation.section_path && (
        <p className="text-xs font-medium text-slate-600">Section: {citation.section_path}</p>
      )}

      <blockquote className="rounded-md border-l-4 border-blue-900 bg-slate-50 p-3 text-sm leading-relaxed text-slate-800">
        {citation.cited_text}
      </blockquote>

      {previewError && (
        <Alert tone="warning" title="Page Preview Unavailable">
          {previewError} Showing verified text citation.
        </Alert>
      )}

      {!citation.preview_available && !previewError && (
        <Alert tone="info" title="Text Citation Only">
          Page preview image is not available for this document. Verified text and page
          reference are shown above.
        </Alert>
      )}

      {citation.preview_available && pageBoxes.length === 0 && (
        <Alert tone="info" title="Visual Highlight Unavailable">
          Bounding-box coordinates are not available for this excerpt; showing full page preview.
        </Alert>
      )}

      {previewImageUrl && (
        <div className="relative overflow-hidden rounded-lg border border-slate-300 bg-white">
          <img
            src={previewImageUrl}
            alt={`PDF page ${citation.page_start} preview for ${citation.regulation_title}`}
            className="block h-auto w-full select-none"
          />
          {pageBoxes.length > 0 && (
            <svg
              aria-label={`Highlighted citation region on page ${citation.page_start}`}
              viewBox={`0 0 ${viewWidth} ${viewHeight}`}
              preserveAspectRatio="none"
              className="pointer-events-none absolute inset-0 h-full w-full"
            >
              {pageBoxes.map((box, idx) => {
                const rect = transformBoxForRotation(box, rawWidth, rawHeight, rotation);
                return (
                  <rect
                    key={`${box.element_id ?? "region"}-${idx}`}
                    x={rect.x}
                    y={rect.y}
                    width={rect.w}
                    height={rect.h}
                    fill="rgba(250, 204, 21, 0.28)"
                    stroke="#ca8a04"
                    strokeWidth={2}
                    rx={2}
                  />
                );
              })}
            </svg>
          )}
        </div>
      )}
    </div>
  );
}
