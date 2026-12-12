import * as assert from "assert";

suite("session model picker", () => {
  test("offers exactly the models the connected backend advertises", async () => {
    const offered: string[][] = [];
    const vscode = {
      window: {
        showQuickPick: async (items: Array<{ model: string }>) => {
          offered.push(items.map(item => item.model));
          return items[0];
        },
        showErrorMessage: () => undefined,
      },
    };
    const Module = require("module") as {
      _load: (name: string, parent: unknown, isMain: boolean) => unknown;
    };
    const load = Module._load;
    Module._load = function (name, parent, isMain) {
      return name === "vscode" ? vscode : load.call(this, name, parent, isMain);
    };
    let selection: typeof import("./sessionModelSelection");
    try {
      selection = require("./sessionModelSelection") as typeof import("./sessionModelSelection");
    } finally {
      Module._load = load;
    }
    const source = {
      serverUrl: () => "https://tars.example.test",
      requestHeaders: () => ({ Authorization: "Bearer test" }),
      fetch: async (_url: string | URL | Request, init?: RequestInit) => {
        assert.strictEqual((init?.headers as Record<string, string>).Authorization, "Bearer test");
        return new Response(JSON.stringify({ models: ["openai/model-a", "openai/model-b"] }));
      },
    };
    assert.strictEqual(await selection.pickSessionModel("Choose model", source, "openai/model-b"), "openai/model-b");
    assert.deepStrictEqual(offered[0], ["openai/model-b", "openai/model-a"]);
    assert.strictEqual(await selection.pickSessionModel("Choose model", {
      ...source,
      fetch: async () => new Response(JSON.stringify({ models: ["openai/model-a"] })),
    }), "openai/model-a");
    assert.deepStrictEqual(offered[1], ["openai/model-a"]);
  });
});
