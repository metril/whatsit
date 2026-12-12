export type Camera = "live" | "phone";

/**
 * Which camera a phone starts with, until its owner switches. "phone" opens the phone's own camera app, which
 * always works. "live" shows the camera on the screen. The owner's camera test decides this one value; it is
 * "phone" until that result is in.
 */
export const DEFAULT_CAMERA: Camera = "phone";

export const CAMERA_KEY = "whatsit.camera";

/** The choice made on this phone, or the default. */
export function chosenCamera(): Camera {
  try {
    const v = localStorage.getItem(CAMERA_KEY);
    return v === "live" || v === "phone" ? v : DEFAULT_CAMERA;
  } catch {
    return DEFAULT_CAMERA;
  }
}

export function chooseCamera(camera: Camera): void {
  try {
    localStorage.setItem(CAMERA_KEY, camera);
  } catch {
    /* storage refused: the choice lasts until the page closes */
  }
}
