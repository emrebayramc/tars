import { strict as assert } from "assert";
import * as fs from "fs";
import * as path from "path";
import * as vm from "vm";
import type { ChatSurface } from "./host";
import { deliverDoneEventToWebview } from "./liveTurnState";
import type { SurfaceState } from "./watchState";

class Element {
  className = "";
  textContent = "";
  dataset: Record<string, string> = {};
  children: Element[] = [];
  disabled = false;
  removed = false;
  listeners: Record<string, () => void> = {};
  classList = { contains: () => false };
  closest(): null { return null; }
  remove(): void { this.removed = true; }
  setAttribute(): void {}
  appendChild(child: Element): void { this.children.push(child); }
  addEventListener(name: string, handler: () => void): void { this.listeners[name] = handler; }
}

function renderControl(visibleText: string, rawText: string, offer?: object, turnUid = "source-turn") {
  const source = new Element();
  source.textContent = visibleText;
  const message = Object.assign(new Element(), {
    dataset: { turnUid }, tarsMessageText: rawText,
    tarsNextAction: offer, querySelectorAll: () => [source],
  });
  const sent: unknown[][] = [];
  const document = {
    body: new Element(),
    createElement: () => new Element(),
    getElementById: () => null,
    querySelectorAll: (selector: string) => selector.startsWith(".msg.") ? [message] : [],
  };
  const context = {
    document,
    window: { sendMessage: (...args: unknown[]) => sent.push(args) },
    MutationObserver: class { observe(): void {} },
  };
  const script = fs.readFileSync(path.resolve(__dirname, "../media/nextActionControls.js"), "utf8");
  vm.runInNewContext(script, context);
  return { message, sent, source };
}

suite("Next action control", () => {
  test("forwards streamed source identity and exact Markdown action", () => {
    const posted: Record<string, unknown>[] = [];
    const payload = {
      text: "Done.\n\nNext action: Run `pytest`.", session_id: "session",
      turn_id: 1, turn_uid: "source-turn", sessions: [],
      next_action: { kind: "execute" as const, scope: "continuation" as const, text: "Run `pytest`." },
    };
    deliverDoneEventToWebview({
      webview: { postMessage: (message: Record<string, unknown>) => posted.push(message) } as unknown as ChatSurface,
      sessionId: "session", state: { watchDeliveredTerminalKeys: [] } as unknown as SurfaceState,
      payload,
    });
    assert.equal(posted[0].turn_uid, "source-turn");
    assert.deepEqual(posted[0].nextAction, payload.next_action);
    const { message, sent, source } = renderControl(
      "Next action: Run pytest.", payload.text, posted[0].nextAction as object,
    );
    assert.equal(source.removed, false);
    message.children[0].children[0].listeners.click();
    assert.equal(sent[0][0], "Run `pytest`.");
    assert.deepEqual(JSON.parse(String(sent[0][7])), {
      turn_uid: "source-turn", scope: "continuation",
    });
  });
});
