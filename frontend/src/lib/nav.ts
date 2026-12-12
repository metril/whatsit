/** Full-page navigation, kept here so tests can observe it. */
export const nav = {
  to(url: string) {
    window.location.assign(url);
  },
};
