/**
 * Build-time configuration (the dashboard is a static export). By default the API is `/api` on the
 * same origin, served by the same process; `next dev` talks to a local API on port 8000.
 */
export type MockSetting = "on" | "off" | "auto";

function parseMock(v: string | undefined | null): MockSetting {
  const s = (v ?? "").trim().toLowerCase();
  if (s === "1" || s === "true" || s === "on" || s === "yes") return "on";
  if (s === "0" || s === "false" || s === "off" || s === "no") return "off";
  return "auto";
}

const DEV = process.env.NODE_ENV === "development";

const config = {
  apiUrl: (process.env.NEXT_PUBLIC_AUTOOPS_API_URL || (DEV ? "http://localhost:8000/api" : "/api")).replace(/\/+$/, ""),
  // a built dashboard must never fall back to demo data when the API is slow or down
  mock: parseMock(process.env.NEXT_PUBLIC_AUTOOPS_MOCK || (DEV ? "auto" : "off")),
};

export function configureRuntime() {
  if (typeof window !== "undefined") {
    // ?mock=1 forces demo data; ?mock=0 forces live (handy for demos).
    const q = new URLSearchParams(window.location.search).get("mock");
    if (q !== null) config.mock = parseMock(q);
  }
}

export function getConfig(): Readonly<typeof config> {
  return config;
}
