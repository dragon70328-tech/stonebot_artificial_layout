import { readFileSync } from "node:fs";

export const name = "stonebot-preset-prompt";
export const inject = ["systemPrompt"];

const instructions = readFileSync(
  new URL("../prompts/stonebot.md", import.meta.url),
  "utf8",
);

/**
 * Preset-scoped prompt section. The row lives inside the `stonebot` Agent
 * preset, so other sessions never receive StoneBot instructions.
 */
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
