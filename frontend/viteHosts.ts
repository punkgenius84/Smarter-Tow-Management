/**
 * Extra Host names the dev server accepts, from `VITE_ALLOWED_HOSTS` (comma-separated).
 *
 * Vite rejects requests whose Host header isn't localhost (DNS-rebinding protection). A
 * forwarded dev URL such as GitHub Codespaces' `*.app.github.dev` needs an explicit entry;
 * `scripts/dev-up.sh` sets exactly that domain. Unset or empty keeps Vite's default. A bare
 * `true` (allow every host) is refused on purpose.
 */
export function allowedHostsFromEnv(value: string | undefined): string[] | undefined {
  const hosts = (value ?? "")
    .split(",")
    .map(host => host.trim())
    .filter(Boolean);
  if (hosts.some(host => host === "true" || host === "*" || host === ".")) {
    throw new Error("VITE_ALLOWED_HOSTS must list specific host names, not a wildcard.");
  }
  return hosts.length ? hosts : undefined;
}
