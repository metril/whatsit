/** What the shoot screen remembers on this phone. Everything is small, and a phone that refuses to store it just asks again. */

export interface Prefs {
  collectionId: string | null;
  placeId: string | null;
  placePath: string[];
}

const none: Prefs = { collectionId: null, placeId: null, placePath: [] };
const prefsKey = (owner: number) => `whatsit.shoot.${owner}`;
const seqKey = (owner: number) => `whatsit.seq.${owner}`;
export const OPENED_KEY = "whatsit.opened";
export const MAX_FILE_BYTES = 50 * 1024 * 1024;

function read(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}
function write(key: string, value: string | null) {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    /* storage refused */
  }
}

/** Collection and place, per person. */
export function loadPrefs(owner: number): Prefs {
  try {
    const v = JSON.parse(read(prefsKey(owner)) ?? "null") as Partial<Prefs> | null;
    if (!v) return none;
    return {
      collectionId: typeof v.collectionId === "string" ? v.collectionId : null,
      placeId: typeof v.placeId === "string" ? v.placeId : null,
      placePath: Array.isArray(v.placePath) ? v.placePath.filter((x): x is string => typeof x === "string") : [],
    };
  } catch {
    return none;
  }
}
export const savePrefs = (owner: number, prefs: Prefs) => write(prefsKey(owner), JSON.stringify(prefs));

/** Order of pressing, whatever the phone's clock says: the last one plus one, or now if that is later (R2). */
export function nextSeq(owner: number): number {
  const last = Number(read(seqKey(owner)));
  const seq = Math.max(Number.isFinite(last) ? last + 1 : 0, Date.now());
  write(seqKey(owner), String(seq));
  return seq;
}

/** Noted before the phone's camera opens. If it is still there on the next load, the photo never came back. */
export const markOpened = () => write(OPENED_KEY, String(Date.now()));
export const clearOpened = () => write(OPENED_KEY, null);
export const photoLost = () => read(OPENED_KEY) !== null;

const IMAGE_NAME = /\.(jpe?g|png|gif|webp|heic|heif|avif|bmp|tiff?)$/i;

/** Why a picked file can't be a photo, or null. Some phones give no type for HEIC, so the name counts too. */
export function refuse(file: File): string | null {
  if (!(file.type.startsWith("image/") || (file.type === "" && IMAGE_NAME.test(file.name)))) return `${file.name} isn't a photo.`;
  if (file.size > MAX_FILE_BYTES) return `${file.name} is over 50 MB.`;
  if (file.size === 0) return `${file.name} is empty.`;
  return null;
}
