import * as assert from "assert";
import { setHost, type EditorHost } from "./host";
import { pickSessionModel } from "./sessionModelSelection";

suite("session model picker", () => {
  test("offers exactly the models the connected backend advertises", async () => {
    const offered: string[][] = [];
    setHost({
      ui: {
        pick: async (items: Array<{ model: string }>) => {
          offered.push(items.map(item => item.model));
          return items[0];
        },
      },
    } as unknown as EditorHost);
    const source = {
      serverUrl: () => "https://tars.example.test",
      requestHeaders: () => ({ Authorization: "Bearer test" }),
      fetch: async (_url: string | URL | Request, init?: RequestInit) => {
        assert.strictEqual((init?.headers as Record<string, string>).Authorization, "Bearer test");
        return new Response(JSON.stringify({ models: ["openai/model-a", "openai/model-b"] }));
      },
    };
    assert.strictEqual(await pickSessionModel("Choose model", source, "openai/model-b"), "openai/model-b");
    assert.deepStrictEqual(offered[0], ["openai/model-b", "openai/model-a"]);
    assert.strictEqual(await pickSessionModel("Choose model", {
      ...source,
      fetch: async () => new Response(JSON.stringify({ models: ["openai/model-a"] })),
    }), "openai/model-a");
    assert.deepStrictEqual(offered[1], ["openai/model-a"]);
  });
});
