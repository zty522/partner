// Lightbox for images inside bubbles: view full size, copy to clipboard, download.
import { useEffect, useState } from "react";

export interface ImageViewerState {
  src: string;
  alt: string;
  name: string;
}

function fileNameOf(image: ImageViewerState): string {
  const raw = image.name || image.alt || "image";
  const clean = raw.trim().replace(/[\\/:*?"<>|]+/g, "_");
  if (/\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(clean)) return clean;
  return `${clean || "image"}.png`;
}

async function blobToPng(blob: Blob): Promise<Blob> {
  if (blob.type === "image/png") return blob;
  const bitmap = await createImageBitmap(blob);
  const canvas = document.createElement("canvas");
  canvas.width = bitmap.width;
  canvas.height = bitmap.height;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("canvas unavailable");
  ctx.drawImage(bitmap, 0, 0);
  return await new Promise<Blob>((resolve, reject) => {
    canvas.toBlob(
      (value) => (value ? resolve(value) : reject(new Error("toBlob failed"))),
      "image/png",
    );
  });
}

async function copyImageToClipboard(src: string): Promise<void> {
  const response = await fetch(src);
  if (!response.ok) throw new Error(`image fetch failed: ${response.status}`);
  const blob = await response.blob();
  const png = await blobToPng(blob);
  const clipboard = navigator.clipboard;
  if (!clipboard || typeof clipboard.write !== "function" || typeof ClipboardItem === "undefined") {
    throw new Error("clipboard image API unavailable");
  }
  await clipboard.write([new ClipboardItem({ "image/png": png })]);
}

export function ImageViewer({ image, onClose }: { image: ImageViewerState; onClose: () => void }) {
  const [copied, setCopied] = useState<"ok" | "fail" | "">("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setCopied("");
    setBusy(false);
  }, [image.src]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const download = fileNameOf(image);
  const onCopy = async () => {
    setBusy(true);
    setCopied("");
    try {
      await copyImageToClipboard(image.src);
      setCopied("ok");
    } catch {
      setCopied("fail");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="image-viewer"
      role="dialog"
      aria-modal="true"
      aria-label="查看图片"
      onClick={onClose}
    >
      <div className="image-viewer-panel" onClick={(event) => event.stopPropagation()}>
        <div className="image-viewer-bar">
          <span className="image-viewer-name">{image.alt || download}</span>
          <span className="image-viewer-actions">
            <button
              type="button"
              className="ghost image-viewer-copy"
              disabled={busy}
              onClick={() => void onCopy()}
            >
              {busy ? "复制中…" : copied === "ok" ? "已复制" : "复制图片"}
            </button>
            <a className="ghost image-viewer-download" href={image.src} download={download}>
              下载
            </a>
            <button type="button" className="ghost image-viewer-close" onClick={onClose}>
              关闭
            </button>
          </span>
        </div>
        <div className="image-viewer-stage">
          <img src={image.src} alt={image.alt || download} />
        </div>
        {copied === "fail" ? (
          <div className="image-viewer-hint">
            复制失败：当前浏览器不允许写入图片剪贴板（可右键另存或点击下载）。
          </div>
        ) : null}
      </div>
    </div>
  );
}
