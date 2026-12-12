import * as vscode from "vscode";

export interface RepositoryTerminalIdentity {
	id: string;
	path: string;
	name: string;
}

export interface RepositoryTerminalManager extends vscode.Disposable {
	toggleForSession(sessionId: string): void;
}

/** Keeps one interactive native terminal alive for each canonical repository identity. */
export function createRepositoryTerminalManager(
	repositoryForSession: (sessionId: string) => RepositoryTerminalIdentity | undefined,
): RepositoryTerminalManager {
	const terminals = new Map<string, vscode.Terminal>();
	let shownRepositoryId: string | undefined;

	const closeListener = vscode.window.onDidCloseTerminal(terminal => {
		for (const [repositoryId, candidate] of terminals) {
			if (candidate === terminal) {
				terminals.delete(repositoryId);
				if (shownRepositoryId === repositoryId) {
					shownRepositoryId = undefined;
				}
				break;
			}
		}
	});

	// Anything that steals the terminal panel (another terminal, the user closing the panel)
	// invalidates our belief that our terminal is on screen, so the next click re-opens it.
	const activeListener = vscode.window.onDidChangeActiveTerminal(terminal => {
		if (shownRepositoryId === undefined) {
			return;
		}
		if (terminals.get(shownRepositoryId) !== terminal) {
			shownRepositoryId = undefined;
		}
	});

	function terminalName(repository: RepositoryTerminalIdentity): string {
		return `TARS · ${repository.name} · ${repository.id.slice(-6)}`;
	}

	function terminalForRepository(repository: RepositoryTerminalIdentity): vscode.Terminal {
		const current = terminals.get(repository.id);
		if (current) {
			return current;
		}

		const name = terminalName(repository);
		const restored = vscode.window.terminals.find(terminal => terminal.name === name);
		const terminal = restored ?? vscode.window.createTerminal({
			name,
			cwd: repository.path,
			isTransient: false,
		});
		terminals.set(repository.id, terminal);
		return terminal;
	}

	function toggleForSession(sessionId: string): void {
		const repository = repositoryForSession(sessionId);
		if (!repository) {
			return;
		}
		if (shownRepositoryId === repository.id) {
			shownRepositoryId = undefined;
			void vscode.commands.executeCommand("workbench.action.closePanel");
			return;
		}
		shownRepositoryId = repository.id;
		terminalForRepository(repository).show(true);
	}

	return {
		toggleForSession,
		dispose: () => {
			closeListener.dispose();
			activeListener.dispose();
			terminals.clear();
			shownRepositoryId = undefined;
		},
	};
}
