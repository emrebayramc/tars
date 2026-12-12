import * as vscode from "vscode";

import { listActivePullRequests, type ActivePullRequest } from "./githubFetch";
import { pickSessionModel } from "./sessionModelSelection";
import { backendScopeId } from "./backendSessionScope";
import type { WebviewMessageControllerOptions } from "./webviewMessageTypes";

interface PullRequestReviewSession {
  pullRequest: ActivePullRequest;
  status: "reviewing" | "awaiting_action";
}

function pullRequestReviewPrompt(pullRequest: ActivePullRequest): string {
  return [
    `Review pull request ${pullRequest.url}.`,
    "This is an explicit read-only code review.",
    "Choose any relevant catalog skills before reviewing.",
    "Use GitHub as the source of truth for the exact PR diff and changed files.",
    "Do not edit files, submit comments, run CI checks, or assess merge readiness.",
    "Return all actionable findings in a concise source-focused format, or state that no blocking issues were found.",
  ].join("\n");
}

function pullRequestFixPrompt(pullRequest: ActivePullRequest): string {
  return [
    `Fix the actionable findings from your completed review of ${pullRequest.url}.`,
    "Work on the pull request head branch and choose any relevant catalog skills.",
    "Verify the fixes, commit the changes, and push them to the pull request branch.",
    "If the review had no actionable findings, make no changes and report that.",
  ].join("\n");
}

function pullRequestSubmitPrompt(pullRequest: ActivePullRequest): string {
  return [
    `Submit the actionable findings from your completed review as GitHub review comments on ${pullRequest.url}.`,
    "Use inline comments attached to the relevant changed lines whenever a finding has a file and line.",
    "Submit one COMMENT review without editing files or changing the pull request.",
    "If there were no actionable findings, submit a COMMENT review stating that no blocking code issues were found.",
  ].join("\n");
}

export function createPullRequestReviewActions(opts: WebviewMessageControllerOptions): {
  handle(webview: vscode.Webview, typed: Record<string, unknown>): Promise<boolean>;
} {
  const reviewSessions = new Map<string, PullRequestReviewSession>();

  async function sendAgentPrompt(webview: vscode.Webview, sessionId: string, prompt: string): Promise<void> {
    webview.postMessage({ type: "userMessage", sessionId, text: prompt });
    await opts.handleChat(webview, prompt);
  }

  return {
    async handle(webview: vscode.Webview, typed: Record<string, unknown>): Promise<boolean> {
      if (typed.type === "listRepositoryPullRequests") {
        const sessionId = String(typed.sessionId || opts.surfaceState(webview).currentSessionId || "").trim();
        const repositoryPath = opts.repositoryPathForSession(sessionId);
        if (!sessionId || !repositoryPath) {
          webview.postMessage({ type: "repositoryPullRequests", sessionId, pullRequests: [] });
          return true;
        }
        try {
          const pullRequests = await listActivePullRequests(repositoryPath);
          webview.postMessage({ type: "repositoryPullRequests", sessionId, pullRequests });
        } catch (error) {
          webview.postMessage({
            type: "repositoryPullRequests",
            sessionId,
            pullRequests: [],
            error: error instanceof Error ? error.message : String(error),
          });
        }
        const reviewSession = reviewSessions.get(sessionId);
        if (reviewSession) {
          webview.postMessage({
            type: reviewSession.status === "awaiting_action"
              ? "pullRequestReviewCompleted"
              : "pullRequestReviewStarted",
            sessionId,
            pullRequestNumber: reviewSession.pullRequest.number,
          });
        }
        return true;
      }

      if (typed.type === "startPullRequestReview") {
        const sourceSessionId = String(typed.sessionId || opts.surfaceState(webview).currentSessionId || "").trim();
        const repositoryPath = opts.repositoryPathForSession(sourceSessionId);
        const pullRequestNumber = Number(typed.pullRequestNumber);
        if (!sourceSessionId || !repositoryPath || !Number.isInteger(pullRequestNumber)) {
          return true;
        }
        let pullRequests: ActivePullRequest[];
        try {
          pullRequests = await listActivePullRequests(repositoryPath);
        } catch (error) {
          vscode.window.showWarningMessage(
            `Could not load pull requests: ${error instanceof Error ? error.message : String(error)}`,
          );
          webview.postMessage({ type: "pullRequestReviewStartFailed", sessionId: sourceSessionId });
          return true;
        }
        const pullRequest = pullRequests.find(item => item.number === pullRequestNumber);
        if (!pullRequest) {
          vscode.window.showWarningMessage(`Pull request #${pullRequestNumber} is no longer active in this repository.`);
          webview.postMessage({ type: "pullRequestReviewStartFailed", sessionId: sourceSessionId });
          return true;
        }
        if (opts.surfaceState(webview).currentSessionId !== sourceSessionId) {
          return true;
        }
        const scope = backendScopeId(opts.serverUrl());
        const model = await pickSessionModel("Choose a model for the pull request review session", {
          fetch: opts.nodeFetch, serverUrl: opts.serverUrl,
          requestHeaders: () => opts.providerHeaders(webview),
          authHeaders: () => opts.requestHeaders(webview),
          configureQwen: opts.configureQwen,
        });
        if (!model || scope !== backendScopeId(opts.serverUrl())) {
          return true;
        }
        const sessionMessage = await opts.newSession(webview, repositoryPath, model);
        if (!sessionMessage) {
          return true;
        }
        const reviewSessionId = String(sessionMessage.sessionId || "").trim();
        if (!reviewSessionId) {
          throw new Error("TARS did not create a pull request review session.");
        }
        reviewSessions.set(reviewSessionId, { pullRequest, status: "reviewing" });
        webview.postMessage({
          type: "pullRequestReviewStarted",
          sessionId: reviewSessionId,
          pullRequestNumber: pullRequest.number,
        });
        await opts.renameSession(webview, reviewSessionId, `PR #${pullRequest.number} Review`);
        await opts.syncDashboardSessionFromChatWebview(webview, reviewSessionId);
        await sendAgentPrompt(webview, reviewSessionId, pullRequestReviewPrompt(pullRequest));
        await opts.syncDashboardSessionFromChatWebview(webview, reviewSessionId);
        return true;
      }

      if (typed.type === "markPullRequestReviewCompleted") {
        const sessionId = String(typed.sessionId || "").trim();
        const reviewSession = reviewSessions.get(sessionId);
        if (reviewSession?.status === "reviewing") {
          reviewSession.status = "awaiting_action";
        }
        return true;
      }

      if (typed.type === "pullRequestReviewAction") {
        const sessionId = String(typed.sessionId || "").trim();
        const action = String(typed.action || "");
        const reviewSession = reviewSessions.get(sessionId);
        if (
          !["fix", "submit", "do_nothing"].includes(action)
          || opts.surfaceState(webview).currentSessionId !== sessionId
          || reviewSession?.status !== "awaiting_action"
        ) {
          return true;
        }
        reviewSessions.delete(sessionId);
        webview.postMessage({ type: "pullRequestReviewActionAccepted", sessionId });
        if (action === "fix") {
          await sendAgentPrompt(webview, sessionId, pullRequestFixPrompt(reviewSession.pullRequest));
        } else if (action === "submit") {
          await sendAgentPrompt(webview, sessionId, pullRequestSubmitPrompt(reviewSession.pullRequest));
        }
        await opts.syncDashboardSessionFromChatWebview(webview, sessionId);
        return true;
      }

      return false;
    },
  };
}
