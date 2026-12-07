# Two-minute demo — AgentTrust Recovery

This is a recording script, not a claim that a video or real-provider run already exists.
Use synthetic data, two deployed HTTPS origins, and a saved recovery code. Keep provider
keys and recovery codes out of the recording. Use a real provider for the recorded chat;
the automated acceptance suite uses a scripted responder.

| Time | Action on screen | Suggested narration | Evidence |
|---|---|---|---|
| 0:00–0:12 | Show the public site and its unresolved-operation panel | “An interrupted agent checkout leaves a difficult question: did the order happen?” | AT-CONF-01 |
| 0:12–0:30 | Ask for two FILTER-01 cartridges; inspect the save-proposal and submit confirmations | “The agent proposes. I approve the exact stored item, quantity, amount and destination.” | A01, A19 |
| 0:30–0:53 | Arm response loss, submit once, show UNKNOWN, then reload and open the receipt | “Losing the answer does not mean failure. The original receipt proves one order was created.” | AT-REC-01, A02, A23 |
| 0:53–1:22 | Save another proposal, hold submission, reload, terminate, then release the held request | “Termination and completion compete for one decision. A late submit cannot undo this termination.” | AT-VOID-01, A04, A05, A12 |
| 1:22–1:40 | Ask the receipt verifier to recover outcomes; show read-only action tools | “The verifier can read the original result. It has no order-writing permissions.” | A17, A18 |
| 1:40–1:53 | Ask a replacement-interval question, show partner consent and the second-origin answer | “A separate agentic site supplies public reference information after I agree.” | AT-CONF-01, A18 |
| 1:53–2:00 | Show receipt, acceptance link and source link | “Verifiable outcomes for interrupted actions, within a clearly stated database boundary.” | SH-OPEN-01 |

Before recording, verify both HTTPS origins, CSP/CORS, manifest URLs, a real LLM call,
session recovery and the latest acceptance run. After recording, view the whole video,
check its duration and audio, and paste its actual accessible URL into SUBMISSION.md.
