/** Full-page navigation, kept here so tests can observe it. */
export const nav = {
  to(url: string) {
    window.location.assign(url);
  },
  /** The address this page was opened at. */
  origin(): string {
    return window.location.origin;
  },
};
