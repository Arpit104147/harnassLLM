export type ChatPhase =
  | "IDLE"
  | "STREAMING"
  | "AWAITING_PERMISSION"
  | "EXECUTING_TOOL"
  | "ERROR"
  | "ABORTED";

export interface PermissionPrompt {
  request_id: string;
  session_id: string;
  action: "fs_read" | "fs_edit" | "cmd_exec" | "network";
  target: string;
  summary: string;
  diff_preview?: string | null;
  risk_level: string;
}

export interface ChatFsmState {
  phase: ChatPhase;
  errorMessage: string | null;
  pendingPermission: PermissionPrompt | null;
  activeToolName: string | null;
}

export type ChatFsmEvent =
  | { type: "SEND_MESSAGE" }
  | { type: "SSE_TOKEN" }
  | { type: "SSE_TOOL_CALL"; toolName: string }
  | { type: "SSE_PERMISSION_REQUEST"; prompt: PermissionPrompt }
  | { type: "PERMISSION_RESOLVED" }
  | { type: "SSE_TOOL_RESULT" }
  | { type: "SSE_DONE" }
  | { type: "USER_ABORT" }
  | { type: "SSE_ABORTED" }
  | { type: "SSE_ERROR"; message: string }
  | { type: "RESTORE"; state: ChatFsmState }
  | { type: "RESET" };

export const initialChatFsmState: ChatFsmState = {
  phase: "IDLE",
  errorMessage: null,
  pendingPermission: null,
  activeToolName: null,
};

/**
 * Deterministic finite-state reducer preventing stuck spinners, double-sends,
 * or orphaned approval cards during 5-6 tok/s streaming and abort flows.
 */
export function chatFsmReducer(
  state: ChatFsmState,
  event: ChatFsmEvent,
): ChatFsmState {
  switch (event.type) {
    case "SEND_MESSAGE": {
      if (
        state.phase === "STREAMING" ||
        state.phase === "AWAITING_PERMISSION" ||
        state.phase === "EXECUTING_TOOL"
      ) {
        return state; // Guard against accidental double-send while in flight
      }
      return {
        phase: "STREAMING",
        errorMessage: null,
        pendingPermission: null,
        activeToolName: null,
      };
    }

    case "SSE_TOKEN": {
      if (state.phase === "IDLE" || state.phase === "EXECUTING_TOOL") {
        return {
          ...state,
          phase: "STREAMING",
          activeToolName: null,
          pendingPermission: null,
        };
      }
      return state;
    }

    case "SSE_TOOL_CALL": {
      return {
        ...state,
        phase: "EXECUTING_TOOL",
        activeToolName: event.toolName,
      };
    }

    case "SSE_PERMISSION_REQUEST": {
      return {
        ...state,
        phase: "AWAITING_PERMISSION",
        pendingPermission: event.prompt,
      };
    }

    case "PERMISSION_RESOLVED": {
      if (state.phase !== "AWAITING_PERMISSION") {
        return { ...state, pendingPermission: null };
      }
      return {
        ...state,
        phase: "EXECUTING_TOOL",
        pendingPermission: null,
      };
    }

    case "SSE_TOOL_RESULT": {
      return {
        ...state,
        phase: "STREAMING",
        activeToolName: null,
        pendingPermission: null,
      };
    }

    case "SSE_DONE": {
      return {
        phase: "IDLE",
        errorMessage: null,
        pendingPermission: null,
        activeToolName: null,
      };
    }

    case "USER_ABORT":
    case "SSE_ABORTED": {
      return {
        phase: "ABORTED",
        errorMessage: null,
        pendingPermission: null,
        activeToolName: null,
      };
    }

    case "SSE_ERROR": {
      return {
        phase: "ERROR",
        errorMessage: event.message,
        pendingPermission: null,
        activeToolName: null,
      };
    }

    // Opening a chat whose answer kept running in the background
    case "RESTORE": {
      return event.state;
    }

    case "RESET": {
      return initialChatFsmState;
    }
  }
}

export function canSubmitPrompt(phase: ChatPhase): boolean {
  return phase === "IDLE" || phase === "ERROR" || phase === "ABORTED";
}

export function isTurnActive(phase: ChatPhase): boolean {
  return (
    phase === "STREAMING" ||
    phase === "EXECUTING_TOOL" ||
    phase === "AWAITING_PERMISSION"
  );
}
