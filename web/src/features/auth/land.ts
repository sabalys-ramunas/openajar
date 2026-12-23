/** Pages the node itself serves, outside this app: a browser's live view (`/view/<workspace>/<name>`). */
const SERVED = /^\/view\//;

export const servedByNode = (path: string): boolean => SERVED.test(path);

/**
 * Go where the sign-in was asked for. This app's own pages open in place; the live view is a page of the
 * node's, so the browser loads it (this app has no route for it, and would say "not found").
 */
export function land(next: string | undefined, push: (path: string) => void, load: (path: string) => void = (path) => location.assign(path)) {
  const path = next ?? '/';
  if (servedByNode(path)) load(path);
  else push(path);
}
