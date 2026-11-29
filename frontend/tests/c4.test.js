// C4: the explanation of the quote recommendation (label under the text).
import { test } from "node:test";
import assert from "node:assert/strict";
import { explanationLabel } from "../src/lib/p2p.js";

test("an AI explanation says it was checked and is advice only", () => {
  assert.match(explanationLabel({ source: "ai" }), /checked against the facts.*Advice only/);
});

test("a plain explanation says why the AI text is not shown", () => {
  assert.equal(explanationLabel({ source: "plain", reason: "number_not_in_facts" }),
               "Plain explanation (the AI used a number that is not in the facts).");
  assert.equal(explanationLabel({ source: "plain", reason: "date_not_in_facts" }),
               "Plain explanation (the AI used a date that is not in the facts).");
  assert.equal(explanationLabel({ source: "plain", reason: "chat_unavailable" }),
               "Plain explanation (the AI is not reachable now).");
  assert.match(explanationLabel({ source: "plain", reason: "input_blocked:PROMPT_INJECTION" }), /input guard/);
  assert.equal(explanationLabel(null), "");
});
