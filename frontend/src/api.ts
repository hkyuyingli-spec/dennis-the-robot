import { ChatApiError, chatApiErrorKind } from "./apiErrors";

export type ChatRole = "user" | "assistant";
export type Language = "en" | "zh" | "id";

export interface ChatMessage {
  role: ChatRole;
  content: string;
}

interface ChatResponse {
  reply: string;
  classical_reference_used: boolean;
}

const apiBase = (
  import.meta.env.VITE_API_URL || "http://localhost:8000"
).replace(/\/+$/, "");

function createInstallId(): string {
  try {
    if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
      return crypto.randomUUID();
    }
  } catch {
    // Fall through to a session-only fallback.
  }

  if (typeof crypto !== "undefined" && typeof crypto.getRandomValues === "function") {
    const bytes = new Uint8Array(16);
    crypto.getRandomValues(bytes);
    return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
  }

  return `fallback-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
}

function readInstallId(): string {
  try {
    const stored = localStorage.getItem("nutribot-install-id");
    if (stored) return stored;
  } catch {
    // localStorage may be unavailable; use an in-memory ID below.
  }

  const installId = createInstallId();
  try {
    localStorage.setItem("nutribot-install-id", installId);
  } catch {
    // Keep the module-level ID in memory for this session.
  }
  return installId;
}

const installId = readInstallId();

export async function sendChat(
  messages: ChatMessage[],
  language: Language,
  signal?: AbortSignal
): Promise<ChatResponse> {
  let response: Response;
  try {
    response = await fetch(`${apiBase}/api/v1/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ messages, language, install_id: installId }),
      signal
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ChatApiError(
      "connection",
      error instanceof Error ? error.message : "Network request failed"
    );
  }

  if (!response.ok) {
    const payload = (await response.json().catch(() => null)) as
      | { detail?: string }
      | null;
    throw new ChatApiError(
      chatApiErrorKind(response.status),
      payload?.detail || "NutriBot could not answer. Please try again.",
      response.status
    );
  }

  return (await response.json()) as ChatResponse;
}
