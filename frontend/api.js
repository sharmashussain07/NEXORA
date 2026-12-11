const API_ROOT = "/api";

export class ApiError extends Error {
  constructor(message, status = 0) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function request(path, options = {}) {
  let response;
  const controller = new AbortController();
  const timeoutMs = options.timeout || 30000;
  const timeoutId = window.setTimeout(
    () => controller.abort(),
    timeoutMs,
  );
  try {
    response = await fetch(`${API_ROOT}${path}`, {
      headers: { Accept: "application/json", ...(options.body ? { "Content-Type": "application/json" } : {}) },
      ...options,
      signal: controller.signal,
    });
  } catch (error) {
    if (error?.name === "AbortError") {
      throw new ApiError("The request timed out. The source may be slow or unavailable; retry after a few seconds.");
    }
    throw new ApiError("Cannot reach NEXORA. Check that the local backend is running.");
  } finally {
    window.clearTimeout(timeoutId);
  }

  const contentType = response.headers.get("content-type") || "";
  const data = contentType.includes("application/json")
    ? await response.json()
    : await response.text();

  if (!response.ok) {
    const message = typeof data === "object" && data !== null
      ? data.detail || "The request could not be completed."
      : data || "The request could not be completed.";
    throw new ApiError(String(message), response.status);
  }
  return data;
}

export const api = {
  investigations: () => request("/investigations"),
  investigation: (id) => request(`/investigations/${encodeURIComponent(id)}`),
  createInvestigation: (details) => request("/investigations", {
    method: "POST",
    body: JSON.stringify(details),
  }),
  collect: (id) => request(`/investigations/${encodeURIComponent(id)}/collect`, {
    method: "POST",
    body: JSON.stringify({}),
    timeout: 90000,
  }),
  ingestUrl: (id, url) => request(`/investigations/${encodeURIComponent(id)}/ingest-url`, {
    method: "POST",
    body: JSON.stringify({ url }),
  }),
  ingestUrls: (id, urls) => request(`/investigations/${encodeURIComponent(id)}/ingest-urls`, {
    method: "POST",
    body: JSON.stringify({ urls }),
  }),
  syntheticDemo: () => request("/demo", {
    method: "POST",
    body: JSON.stringify({}),
  }),
  async exportReport(id) {
    return request(`/investigations/${encodeURIComponent(id)}/export`);
  },
  compareClaims: (left_claim, right_claim) => request("/claims/compare", {
    method: "POST",
    body: JSON.stringify({ left_claim, right_claim }),
  }),
  compareStoredClaims: (id, left_claim_id, right_claim_id) => request(
    `/investigations/${encodeURIComponent(id)}/claims/compare`,
    {
      method: "POST",
      body: JSON.stringify({ left_claim_id, right_claim_id }),
    },
  ),
  generateClaimEmbeddings: (id) => request(
    `/investigations/${encodeURIComponent(id)}/claims/embeddings`,
    { method: "POST", body: JSON.stringify({}) },
  ),
  communities: (id) => request(`/investigations/${encodeURIComponent(id)}/communities`),
  temporalNullModel: (id) => request(`/investigations/${encodeURIComponent(id)}/temporal-null-model`),
  coordinationIndicators: (id) => request(`/investigations/${encodeURIComponent(id)}/coordination-indicators`),
  timeline: (id) => request(`/investigations/${encodeURIComponent(id)}/timeline`),
  semanticStatus: () => request("/semantic/status"),
  evaluationReport: () => request("/evaluation/report"),
};
