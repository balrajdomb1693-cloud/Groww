import type { ChatResponse, ExamplesResponse } from "./types";

/**
 * With the default Next rewrite, requests stay on the frontend origin and are
 * proxied to FastAPI. Set `NEXT_PUBLIC_API_BASE` only when the API lives on a
 * different origin.
 */
const API_BASE = (process.env.NEXT_PUBLIC_API_BASE ?? "").replace(/\/+$/, "");
const REQUEST_TIMEOUT_MS = 15_000;

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

async function readDetail(response: Response): Promise<string> {
  try {
    const payload: unknown = await response.json();
    if (
      payload &&
      typeof payload === "object" &&
      "detail" in payload &&
      typeof (payload as { detail: unknown }).detail === "string"
    ) {
      return (payload as { detail: string }).detail;
    }
  } catch {
    // Fall through to a generic message; never surface a stack trace.
  }
  return `Request failed with status ${response.status}.`;
}

async function request<T>(
  path: string,
  init: RequestInit,
  outerSignal?: AbortSignal,
): Promise<T> {
  const controller = new AbortController();
  let timedOut = false;

  const timer = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, REQUEST_TIMEOUT_MS);

  const forwardAbort = () => controller.abort();
  outerSignal?.addEventListener("abort", forwardAbort, { once: true });

  try {
    const response = await fetch(`${API_BASE}${path}`, {
      ...init,
      cache: "no-store",
      signal: controller.signal,
      headers: {
        Accept: "application/json",
        ...(init.headers ?? {}),
      },
    });

    if (!response.ok) {
      throw new ApiError(response.status, await readDetail(response));
    }

    return (await response.json()) as T;
  } catch (error) {
    if (timedOut) {
      throw new ApiError(
        0,
        "The answer service took too long to respond. Please try again.",
      );
    }
    if (error instanceof ApiError) throw error;
    if (outerSignal?.aborted) throw error;
    throw new ApiError(
      0,
      "I couldn't reach the answer service. Check that the backend is running, then try again.",
    );
  } finally {
    window.clearTimeout(timer);
    outerSignal?.removeEventListener("abort", forwardAbort);
  }
}

export function getExamples(signal?: AbortSignal): Promise<ExamplesResponse> {
  return request<ExamplesResponse>("/api/examples", { method: "GET" }, signal);
}

export function postChat(
  question: string,
  signal?: AbortSignal,
): Promise<ChatResponse> {
  return request<ChatResponse>(
    "/api/chat",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
    },
    signal,
  );
}
