export type ChatApiErrorKind =
  | "connection"
  | "backend_configuration"
  | "provider"
  | "rate_limit"
  | "daily_limit"
  | "global_limit"
  | "service_paused"
  | "message_too_long"
  | "http";

export class ChatApiError extends Error {
  readonly kind: ChatApiErrorKind;
  readonly status?: number;
  readonly code?: string;

  constructor(
    kind: ChatApiErrorKind,
    message: string,
    status?: number,
    code?: string,
  ) {
    super(message);
    this.kind = kind;
    this.status = status;
    this.code = code;
    this.name = "ChatApiError";
  }
}

export function chatApiErrorKind(status: number): ChatApiErrorKind {
  return status === 429 ? "rate_limit" : status === 502 ? "provider" : status === 503 ? "backend_configuration" : "http";
}

export function chatApiErrorCodeKind(code?: string): ChatApiErrorKind | undefined {
  if (code === "daily_limit") return "daily_limit";
  if (code === "global_limit") return "global_limit";
  if (code === "service_paused") return "service_paused";
  if (code === "message_too_long") return "message_too_long";
  return undefined;
}
