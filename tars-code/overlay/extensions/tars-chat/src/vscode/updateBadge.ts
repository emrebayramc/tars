import * as vscode from "vscode";

let view: vscode.WebviewView | undefined;
let available: { build: string; message: string } | undefined;

function render(): void {
  void vscode.commands.executeCommand("setContext", "tars.updateAvailable", Boolean(available));
  if (!view) {
    return;
  }
  view.badge = available ? { value: 1, tooltip: available.message } : undefined;
  view.description = available ? `Update ${available.build}` : undefined;
}

export function setAvailableUpdate(update: { build: string; message: string } | undefined): void {
  available = update;
  render();
}

export function setTarsUpdateView(nextView: vscode.WebviewView): void {
  view = nextView;
  render();
}

export function clearTarsUpdateView(disposedView: vscode.WebviewView): void {
  if (view === disposedView) {
    view = undefined;
  }
}
