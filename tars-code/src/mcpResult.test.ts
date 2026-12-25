import { strict as assert } from "assert";
import { suite, test } from "mocha";
import { isMcpRateLimitedResponse, mcpToolResultText } from "./mcpResult";

suite("MCP result status", () => {
  test("does not infer a rate limit from successful notebook output", () => {
    const result = {
      content: [{ type: "text", text: "time=19.671429719; HASH_COMPARISON=PASS" }],
      isError: false,
    };

    assert.strictEqual(isMcpRateLimitedResponse(200), false);
    assert.deepStrictEqual(JSON.parse(mcpToolResultText(result)), result);
    assert.ok(!mcpToolResultText(result).includes("RATE_LIMITED:"));
  });

});
