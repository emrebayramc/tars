/* Authenticated backend mapping is separate from UI/session-summary repository hydration. */
import { canonicalLocalDirectory, executionDigest, startupExecutionPolicy, type ExecutionPolicy, type ExecutorContext } from './executionPolicy';
import { isBackendUnavailableResponse } from './chatRetryQueue';

export interface BackendExecutionPolicy extends ExecutionPolicy { configured: boolean; version: 1; revision: string; owner_id: string; invalid?: boolean; }
export type ReceiptMapping = Omit<ExecutorContext, 'context_id' | 'context_epoch' | 'expires_at'>;
export class RetryableExecutionPolicyError extends Error {}
interface ContextDependencies {
  fetch: typeof globalThis.fetch;
  headers: () => Record<string, string>;
  updateCookie: (response: Response) => void;
  currentOrigin: () => string;
  selectedLocalRoot: (sessionId: string) => string | undefined;
  executorId: string;
}

export class ExecutorContextRegistry {
  private contexts = new Map<string, ExecutorContext>();
  constructor(private readonly deps: ContextDependencies) { }
  async prepare(base: string, sessionId: string): Promise<void> {
    const policy = await this.policy(base);
    if (startupExecutionPolicy.configured && policy) await this.register(base, sessionId, sessionId, policy);
  }
  async policy(base: string): Promise<BackendExecutionPolicy | undefined> {
    if (startupExecutionPolicy.invalid) throw new Error('BLOCKED: invalid execution startup policy');
    let response: Response;
    try {
      response = await this.deps.fetch(`${base}/api/execution-policy`, {
        headers: this.deps.headers(), redirect: 'error', signal: AbortSignal.timeout(15000),
      });
    } catch (error) {
      throw new RetryableExecutionPolicyError(`Execution policy discovery could not reach the backend: ${String(error)}`);
    }
    this.deps.updateCookie(response);
    if (isBackendUnavailableResponse(response.status)) {
      throw new RetryableExecutionPolicyError(`Execution policy backend is temporarily unavailable: HTTP ${response.status}`);
    }
    if (response.status === 404 && !startupExecutionPolicy.configured) return undefined;
    if (!response.ok) throw new Error('BLOCKED: authoritative execution policy unavailable');
    const policy = await this.readResponseJson<BackendExecutionPolicy>(response);
    if (policy.version !== 1 || typeof policy.configured !== 'boolean' || !['deny', 'allowlist', 'full'].includes(policy.security)
      || !['off', 'on-miss', 'always'].includes(policy.ask) || !policy.owner_id || policy.invalid
      || policy.revision !== executionDigest({ version: 1, configured: policy.configured, security: policy.security, ask: policy.ask, invalid: false })) {
      throw new Error('BLOCKED: invalid authoritative execution policy');
    }
    if (policy.configured !== startupExecutionPolicy.configured || (policy.configured
      && (policy.security !== startupExecutionPolicy.policy?.security || policy.ask !== startupExecutionPolicy.policy?.ask))) {
      throw new Error('BLOCKED: extension and backend execution startup policies do not match');
    }
    return Object.freeze(policy);
  }
  async receiptMapping(base: string, sessionId: string, visibleSessionId: string, policy: BackendExecutionPolicy): Promise<ReceiptMapping> {
    const origin = new URL(base).origin;
    if (origin !== new URL(this.deps.currentOrigin()).origin) throw new Error('BLOCKED: backend origin changed');
    const candidate = this.deps.selectedLocalRoot(visibleSessionId);
    if (!candidate) throw new Error('BLOCKED: repository was not selected locally for execution');
    const root = canonicalLocalDirectory(candidate);
    const stateResponse = await this.fetchForRegistration(`${base}/api/sessions/${encodeURIComponent(visibleSessionId)}/state`, {
      headers: this.deps.headers(), redirect: 'error', signal: AbortSignal.timeout(15000),
    });
    this.deps.updateCookie(stateResponse);
    if (!stateResponse.ok) throw new Error('BLOCKED: owned session state unavailable; create or select the session first');
    const state = await this.readResponseJson<{ session_id?: string; repository_id?: string }>(stateResponse);
    if (state.session_id !== visibleSessionId || !state.repository_id) throw new Error('BLOCKED: authoritative session repository unavailable');
    const mapping = Object.freeze({ origin, owner_id: policy.owner_id, session_id: sessionId, visible_session_id: visibleSessionId,
      executor_id: this.deps.executorId, repository_id: state.repository_id, local_root: root, local_cwd: root, policy_revision: policy.revision });
    this.assertMapping(mapping);
    return mapping;
  }
  async register(base: string, sessionId: string, visibleSessionId: string, policy: BackendExecutionPolicy): Promise<ExecutorContext> {
    const { origin, ...expected } = await this.receiptMapping(base, sessionId, visibleSessionId, policy);
    const response = await this.fetchForRegistration(`${base}/api/repositories/executor-context`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', ...this.deps.headers() }, redirect: 'error',
      body: JSON.stringify({ ...expected, capability: 'tars-execution-v1' }),
      signal: AbortSignal.timeout(15000),
    });
    this.deps.updateCookie(response);
    if (!response.ok) throw new Error('BLOCKED: authenticated executor context registration rejected');
    const payload = await this.readResponseJson<{ ok?: boolean; context?: ExecutorContext }>(response);
    const value = payload.context;
    if (payload.ok !== true || !value) throw new Error('BLOCKED: missing authenticated executor context');
    if (!/^[A-Za-z0-9_-]+$/.test(value.context_id) || !(typeof value.context_epoch === 'string' && /^[A-Za-z0-9_-]+$/.test(value.context_epoch) || Number.isSafeInteger(value.context_epoch)) || !Number.isFinite(value.expires_at) || value.expires_at * 1000 <= Date.now()
      || Object.entries(expected).some(([key, entry]) => value[key as keyof ExecutorContext] !== entry)) throw new Error('BLOCKED: executor context response mismatch');
    const context = Object.freeze({ ...value, origin });
    this.assertMapping(context);
    this.contexts.set(this.key(context), context);
    return context;
  }
  private async fetchForRegistration(url: string, init: RequestInit): Promise<Response> {
    let response: Response;
    try {
      response = await this.deps.fetch(url, init);
    } catch (error) {
      throw new RetryableExecutionPolicyError(`Execution permission preparation could not reach the backend: ${String(error)}`);
    }
    if (isBackendUnavailableResponse(response.status)) {
      throw new RetryableExecutionPolicyError(`Execution permission backend is temporarily unavailable: HTTP ${response.status}`);
    }
    return response;
  }
  private async readResponseJson<T>(response: Response): Promise<T> {
    try {
      return await response.json() as T;
    } catch (error) {
      if (error instanceof SyntaxError) throw error;
      throw new RetryableExecutionPolicyError(`Execution permission backend response was interrupted: ${String(error)}`);
    }
  }
  assertMapping(mapping: Readonly<ReceiptMapping>): void {
    if (new URL(this.deps.currentOrigin()).origin !== mapping.origin
      || canonicalLocalDirectory(this.deps.selectedLocalRoot(mapping.visible_session_id) || '') !== mapping.local_root) {
      throw new Error('BLOCKED: execution mapping changed');
    }
  }
  registered(mapping: Readonly<ReceiptMapping>): ExecutorContext | undefined {
    this.assertMapping(mapping);
    const context = this.contexts.get(this.key(mapping));
    return context && context.expires_at * 1000 > Date.now()
      && Object.entries(mapping).every(([k, v]) => context[k as keyof ExecutorContext] === v) ? context : undefined;
  }
  assertCurrent(context: Readonly<ExecutorContext>): void {
    this.assertMapping(context);
    if (this.contexts.get(this.key(context))?.context_id !== context.context_id
      || this.contexts.get(this.key(context))?.context_epoch !== context.context_epoch) {
      throw new Error('BLOCKED: execution mapping changed');
    }
  }
  private key(context: Readonly<ReceiptMapping>): string {
    return executionDigest([context.origin, context.owner_id, context.executor_id, context.session_id, context.visible_session_id, context.repository_id]);
  }
}
