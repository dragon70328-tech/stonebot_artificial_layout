import { readFileSync } from "node:fs";

export const name = "dsh-stonebot-artificial-stone-layout";
export const inject = ["systemPrompt"];

const instructions = readFileSync(
  new URL("../prompts/stonebot.md", import.meta.url),
  "utf8",
);

// Keep the product behavior with the plugin instead of asking every user to
// paste a system prompt. The MCP client remains a separate installed row.
export function apply(ctx) {
  ctx.effect(() =>
    ctx.systemPrompt.section({
      name: "integration:stonebot",
      order: 3200,
      text: instructions,
      interpolate: false,
    }),
  );
}
