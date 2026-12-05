// Shows one page of an allowlisted source PDF with PDF.js (worker bundled locally, no CDN) and draws the stored box on it, if the API sent one.
import * as pdfjs from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { useEffect, useRef, useState } from "react";
import { evidenceFileUrl } from "./api";
import type { PdfBox } from "./types";

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl; // the worker file comes from our own bundle, never from a network address

const SCALE = 1.2;

interface Props {
  fileId: string;
  page: number;
  box: PdfBox | null;
}

export default function PdfView({ fileId, page, box }: Props) {
  const canvas = useRef<HTMLCanvasElement | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    const task = pdfjs.getDocument({ url: evidenceFileUrl(fileId) });
    task.promise
      .then(async (pdf) => {
        const pg = await pdf.getPage(page);
        const viewport = pg.getViewport({ scale: SCALE });
        const el = canvas.current;
        const ctx = el?.getContext("2d");
        if (!live || !el || !ctx) return;
        el.width = viewport.width;
        el.height = viewport.height;
        await pg.render({ canvas: el, canvasContext: ctx, viewport }).promise;
      })
      .catch((e: unknown) => live && setFailure(e instanceof Error ? e.message : String(e)));
    return () => {
      live = false;
      void task.destroy();
    };
  }, [fileId, page]);

  // Layout only: the stored box (PDF points, top-left origin) is scaled to the canvas. The page shows no computed value.
  const frame = box
    ? { left: Number(box.x0) * SCALE, top: Number(box.y0) * SCALE, width: (Number(box.x1) - Number(box.x0)) * SCALE, height: (Number(box.y1) - Number(box.y0)) * SCALE }
    : null;
  return (
    <div className="pdf-view">
      {failure && (
        <p role="alert" className="error">
          Could not show the PDF page: {failure}
        </p>
      )}
      <div className="pdf-frame">
        <canvas ref={canvas} aria-label={`PDF page ${page}`} />
        {frame && <div className="pdf-box" data-testid="pdf-box" style={frame} />}
      </div>
    </div>
  );
}
