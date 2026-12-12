import { randomUUID } from "crypto";

export const EXECUTOR_CLOCK_DOMAIN = randomUUID();

/** Client-clock observations, never proof of execution success or authorization. */
export interface ExecutionTiming {
	executor_clock_domain?: string;
	executor_received_at?: number;
	executor_started_at?: number;
	executor_finished_at?: number;
	executor_duration_seconds?: number;
	process_started_at?: number;
	process_exited_at?: number;
	process_duration_seconds?: number;
	callback_sent_at?: number;
	callback_clock_domain?: string;
	callback_attempt?: number;
}
