import { contextBridge, ipcRenderer } from "electron";

if (location.origin === "tars://shell") {
  contextBridge.exposeInMainWorld("tarsShell", {
    send: (action: string, value?: unknown) => ipcRenderer.send("shell:action", action, value),
    panel: (method: string, ...values: unknown[]) => ipcRenderer.invoke("shell:panel", method, values),
    startSession: (message: unknown) => ipcRenderer.invoke("shell:start-session", message),
    onEvent: (listener: (name: string, value: unknown) => void) => {
      ipcRenderer.on("shell:event", (_event, name: string, value: unknown) => listener(name, value));
    },
  });
} else if (location.origin === "tars://page") {
  // The bridge the scripts in media/ expect.
  let state: unknown = ipcRenderer.sendSync("page:get-state");
  contextBridge.exposeInMainWorld("acquireTarsApi", () => ({
    postMessage: (message: unknown) => ipcRenderer.send("page:message", message),
    getState: () => state,
    setState: (next: unknown) => {
      state = next;
      ipcRenderer.send("page:set-state", next);
      return next;
    },
  }));
  ipcRenderer.on("page:post", (_event, message: unknown) => window.postMessage(message, location.origin));
  ipcRenderer.on("page:click", (_event, id: string) => document.getElementById(id)?.click());
  // A page can take the keyboard only once it is drawn.
  let focusFrame = 0;
  ipcRenderer.on("page:cancel-focus", () => cancelAnimationFrame(focusFrame));
  ipcRenderer.on("page:focus-message", () => {
    cancelAnimationFrame(focusFrame);
    focusFrame = requestAnimationFrame(() => (document.getElementById("input") ?? window).focus());
  });
  window.addEventListener("DOMContentLoaded", () => ipcRenderer.send("page:ready"));
}
