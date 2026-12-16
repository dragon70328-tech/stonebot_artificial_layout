window.__ModuleLoader__.load({
  id: "dsh-stonebot-artificial-stone-layout",
  factory(require) {
    const React = require("react");
    const h = React.createElement;
    const PROJECT_ROOT = __STONEBOT_PROJECT_ROOT_JSON__;
    const ICON_URL = __STONEBOT_ICON_DATA_URL_JSON__;
    const PANEL_ID = "stonebot-artificial-layout";
    const ENTRY_LABEL = "stonebot_artificial_layout";

    function StoneBotIcon({ size = 16 }) {
      return h("img", {
        src: ICON_URL,
        width: size,
        height: size,
        alt: "",
        "aria-hidden": true,
        draggable: false,
        style: {
          display: "block",
          width: size,
          height: size,
          objectFit: "contain",
          flex: "none",
        },
      });
    }

    function StoneBotEntryPage({ open, projectRoot }) {
      const [phase, setPhase] = React.useState("opening");
      const [error, setError] = React.useState("");

      const launch = React.useCallback(() => {
        let active = true;
        setPhase("opening");
        setError("");
        Promise.resolve(open()).then(
          () => {
            if (active) setPhase("opened");
          },
          (reason) => {
            if (!active) return;
            setPhase("error");
            setError(reason instanceof Error ? reason.message : String(reason));
          },
        );
        return () => {
          active = false;
        };
      }, [open]);

      React.useEffect(() => launch(), [launch]);

      return h(
        "div",
        {
          style: {
            minHeight: "100%",
            display: "grid",
            placeItems: "center",
            padding: "32px",
            color: "var(--dsw-alias-label-primary)",
            background: "var(--dsw-alias-bg-layer-1, transparent)",
          },
        },
        h(
          "section",
          {
            "aria-busy": phase === "opening",
            style: {
              width: "min(520px, 100%)",
              display: "grid",
              justifyItems: "center",
              gap: "14px",
              padding: "32px 28px",
              border: "1px solid var(--dsw-alias-border-l2)",
              borderRadius: "18px",
              background: "var(--dsw-alias-bg-layer-2, rgba(127,127,127,.08))",
              textAlign: "center",
            },
          },
          h(StoneBotIcon, { size: 76 }),
          h(
            "div",
            { style: { fontSize: "20px", fontWeight: 650 } },
            "stonebot_artificial_layout",
          ),
          h(
            "div",
            {
              style: {
                fontSize: "13px",
                lineHeight: "20px",
                color: "var(--dsw-alias-label-secondary)",
              },
            },
            phase === "opening"
              ? "正在打开 StoneBot 审图排板对话…"
              : phase === "opened"
                ? "StoneBot 对话已打开。"
                : "无法打开 StoneBot 对话。",
          ),
          h(
            "code",
            {
              style: {
                maxWidth: "100%",
                padding: "6px 10px",
                borderRadius: "8px",
                background: "var(--dsw-alias-bg-layer-3, rgba(127,127,127,.08))",
                color: "var(--dsw-alias-label-tertiary)",
                fontFamily: "ui-monospace, Consolas, monospace",
                fontSize: "11px",
                overflowWrap: "anywhere",
              },
            },
            projectRoot,
          ),
          phase === "error"
            ? h(
                "div",
                {
                  role: "alert",
                  style: {
                    color: "var(--dsw-alias-state-error-primary)",
                    fontSize: "12px",
                    lineHeight: "18px",
                    overflowWrap: "anywhere",
                  },
                },
                error || "未知错误",
              )
            : null,
          phase === "error"
            ? h(
                "button",
                {
                  type: "button",
                  onClick: launch,
                  style: {
                    height: "32px",
                    padding: "0 14px",
                    borderRadius: "9px",
                    border: "1px solid var(--dsw-alias-border-l2)",
                    background: "transparent",
                    color: "var(--dsw-alias-label-primary)",
                    cursor: "pointer",
                    fontSize: "13px",
                  },
                },
                "重试",
              )
            : null,
        ),
      );
    }

    return {
      inject: ["slots", "uiWorkspace", "workspaces"],
      apply(ctx) {
        let opening = null;
        const openStoneBot = () => {
          if (opening !== null) return opening;
          opening = (async () => {
            const workspace = await ctx.workspaces.create({ path: PROJECT_ROOT });
            await ctx.uiWorkspace.openWorkspace(workspace.workspaceId, undefined, {
              agentPreset: "stonebot",
            });
          })();
          opening = opening.finally(() => {
            opening = null;
          });
          return opening;
        };

        const EntryPage = () =>
          h(StoneBotEntryPage, { open: openStoneBot, projectRoot: PROJECT_ROOT });

        ctx.slots.inject("main", () =>
          ctx.slots.register(
            { name: "main", key: PANEL_ID },
            EntryPage,
          ),
        );
        ctx.slots.inject("sidebar.panellist", () =>
          ctx.slots.register(
            {
              name: "sidebar.panellist",
              id: PANEL_ID,
              order: 2,
              label: () => ENTRY_LABEL,
            },
            StoneBotIcon,
          ),
        );
      },
    };
  },
});
