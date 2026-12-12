export const MAX_PIXELS = 16_000_000;
const QUALITY = 0.92;

/** The size to draw at: the picture's own, or smaller so it never passes 16 megapixels. */
export function fitWithin(width: number, height: number, maxPixels = MAX_PIXELS): { width: number; height: number } {
  if (width * height <= maxPixels) return { width, height };
  const k = Math.sqrt(maxPixels / (width * height));
  return { width: Math.floor(width * k), height: Math.floor(height * k) };
}

/** The frame on screen as a JPEG. Rejects, and so saves nothing, if there is no picture to take. */
export async function drawStill(video: HTMLVideoElement): Promise<Blob> {
  if (!video.videoWidth || !video.videoHeight) throw new Error("The camera has no picture yet.");
  const { width, height } = fitWithin(video.videoWidth, video.videoHeight);
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("This phone can't draw the picture.");
  ctx.drawImage(video, 0, 0, width, height);
  const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/jpeg", QUALITY));
  canvas.width = canvas.height = 0; // lets the phone free the memory at once
  if (!blob || blob.size === 0) throw new Error("The picture came out empty.");
  return blob;
}
