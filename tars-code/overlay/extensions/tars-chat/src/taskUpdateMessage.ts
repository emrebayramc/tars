import type { ObjectiveTreePayload } from './sessionMessages';

export interface TaskUpdatePayload {
  tasks?: Array<{ id: string; description: string; status: string }>;
  main_objective?: string;
  objective_tree?: ObjectiveTreePayload | null;
}

export function buildTaskUpdateMessage(sessionId: string | undefined, eventData: string): Record<string, unknown> {
  const payload = JSON.parse(eventData) as TaskUpdatePayload;
  return {
    type: "taskUpdate",
    sessionId,
    tasks: payload.tasks || [],
    objectiveTree: payload.objective_tree || null,
    ...(typeof payload.main_objective === "string" ? { mainObjective: payload.main_objective } : {}),
  };
}
