import type {
  ActiveModelPayload,
  ContextInspectorPayload,
  LiveStreamSnapshot,
  SkillsPayload,
  UsagePayload,
} from "./watchState";
import type { ToolAvailabilityNotice } from "./toolAvailability";
import type { NextActionPayload } from "./liveTurnState";

export interface SessionSummary {
  id: string;
  title: string;
  updated_at: string;
  working_dir?: string;
  repository_id?: string;
  repository_name?: string;
}

export interface RepositoryGroup {
  id: string;
  name: string;
  path: string;
  session_count: number;
  pinned: boolean;
  hidden: boolean;
  unavailable?: boolean;
}

export interface ObjectiveTreePayload {
  revision: number;
  root_id: string | null;
  active_node_id: string | null;
  nodes: Array<{
    id: string;
    parent_id: string | null;
    description: string;
    status: string;
    required: boolean;
    blocked_reason?: string;
    blocked_at_turn?: number | null;
  }>;
}

export interface SessionStatePayload {
  session_id?: string;
  user_id?: string;
  working_dir?: string;
  repository_id?: string;
  main_objective?: string;
  objective_tree?: ObjectiveTreePayload | null;
  accepted_queued_message_ids?: string[];
  accepted_queue_origin_ids?: string[];
  session_model?: string;
  session_effort?: string;
  sessions?: SessionSummary[];
  repositories?: RepositoryGroup[];
  history?: Array<{
    role: string;
    content: string;
    extras?: {
      tool_availability?: ToolAvailabilityNotice[];
      approval?: string;
      questions?: Array<{ id: string; prompt: string; options: Array<{ id: string; label: string; scope?: "continuation" | "correction" | "new_goal" }>; allow_multiple?: boolean }>;
      questions_preamble?: string;
      question_answers?: Array<{ question_id: string; option_ids?: string[]; labels?: string[]; text?: string; scope?: "continuation" | "correction" | "new_goal" }>;
      next_action?: NextActionPayload;
      selected_work?: { text: string; root_id: string; node_id: string; revision: number };
    };
    turn_id?: number;
    turn_uid?: string;
  }>;
  history_delta?: NonNullable<SessionStatePayload["history"]>;
  history_mode?: "append" | "replace";
  history_length?: number;
  history_fingerprint?: string;
  turn_evidence_rounds?: Array<{ iteration: number; summary: string; output_excerpt: string }>;
  turn_active?: boolean;
  session_draining?: boolean;
  pending?: string | null;
  active_agent_turns?: number;
  turns?: Array<{ turn_id: number; turn_uid?: string; status: string; reason?: string; assistant_text?: string;
    extras?: { tool_availability?: ToolAvailabilityNotice[] } }>;
  live_stream?: LiveStreamSnapshot | null;
  context_inspector?: ContextInspectorPayload;
  skills?: SkillsPayload;
  active_model?: ActiveModelPayload;
  usage?: UsagePayload;
  task_list?: Array<{ id: string; description: string; status: string }>;
}

export function emptyLoadSessionMessage(
  sessionId: string,
  sessions: SessionSummary[] = [],
  loading = false,
  repositories?: RepositoryGroup[],
): Record<string, unknown> {
  return {
    type: "loadSession",
    background: false,
    loading,
    sessionId,
    sessions,
    repositories,
    history: [],
    turnEvidenceRounds: [],
    turnActive: false,
    turns: [],
    liveStream: null,
    contextInspector: { records: [] },
    skills: { active: [], available: [] },
    activeModel: null,
    sessionModel: "",
    sessionEffort: "",
    usage: null,
    mainObjective: "",
    taskList: [],
    objectiveTree: null,
  };
}

export function buildLoadSessionMessage(
  sessionId: string,
  payload: SessionStatePayload,
  background = false,
): Record<string, unknown> {
  const lastTurn = payload.turns?.at(-1);
  const lastMessage = payload.history?.at(-1);
  // The admission lock may still be held after a terminal has been persisted.
  // Render the journal's completed/waiting turn, not its stale streaming buffers.
  const hasTerminal = lastTurn && lastMessage?.role === "assistant"
    && lastMessage.turn_id === lastTurn.turn_id
    && ["completed", "awaiting_approval", "awaiting_question", "failed", "interrupted"].includes(lastTurn.status);
  const turnActive = payload.turn_active === true && !hasTerminal;
  const liveStream = hasTerminal ? null : payload.live_stream || null;
  return {
    type: "loadSession",
    background,
    sessionId,
    userId: payload.user_id || "",
    workingDir: payload.working_dir || "",
    repositoryId: payload.repository_id || "",
    sessions: payload.sessions || [],
    repositories: payload.repositories || [],
    history: payload.history || [],
    historyFingerprint: payload.history_fingerprint || "",
    turnEvidenceRounds: payload.turn_evidence_rounds || [],
    turnActive,
    sessionDraining: payload.session_draining,
    pending: typeof payload.pending === "string" ? payload.pending : null,
    activeAgentTurns: typeof payload.active_agent_turns === "number" ? payload.active_agent_turns : 0,
    turns: payload.turns || [],
    liveStream,
    contextInspector: payload.context_inspector || liveStream?.context_inspector || { records: [] },
    skills: payload.skills || liveStream?.skills || { active: [], available: [] },
    activeModel: payload.active_model || liveStream?.active_model || null,
    sessionModel: payload.session_model,
    sessionEffort: payload.session_effort || "",
    usage: payload.usage || liveStream?.usage || null,
    mainObjective: payload.main_objective || "",
    taskList: payload.task_list || [],
    objectiveTree: payload.objective_tree || null,
    acceptedQueuedMessageIds: payload.accepted_queued_message_ids,
    acceptedQueueOriginIds: payload.accepted_queue_origin_ids,
  };
}
