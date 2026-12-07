// Mounts the directory assistant. This site has no irreversible actions.
export class AssistantMount {
  static async start() {
    const status = document.querySelector("#assistant-status");
    const siteBase = new URL("./", import.meta.url).href;
    try {
      const { boot } = await import("./runtime/index.js");
      const booted = await boot("#agent-app", {
        originUrl: siteBase,
        sandboxWorkerUrl: new URL("runtime/sandbox-worker.js", siteBase).href,
      });
      const engine = booted.engine;
      const needsKey = !engine.mockLLM && !engine.publisherFundedLLM && (!engine.byokKey || engine.byokKey === "demo");
      status.textContent = needsKey ? "Assistant needs your AI provider key. Add it in AI model settings below." : "Assistant connected.";
      return engine;
    } catch (error) {
      status.textContent = "The assistant could not load. The reference table above still works.";
      console.error("Assistant startup failed", error);
      return null;
    }
  }
}
AssistantMount.start();
