/** Names of the Homebox items photos are aimed at. The server keeps only the id, so the name is remembered from the pick. */
const names = new Map<string, string>();
export const rememberItem = (id: string, name: string) => void names.set(id, name);
export const targetText = (id: string) => `Adds photos to ${names.get(id) ?? "an item in Homebox"}`;
