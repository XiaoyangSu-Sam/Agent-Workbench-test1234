# Continue a long conversation

Agent Lab shortens the history sent to the model as a conversation grows. Keep using the same chat. Earlier messages, tool requests, results and the conversation ID stay in its local SQLite transcript. This applies to ordinary conversations, specialists, delegated chats and each round of a persistent goal.

## When a handoff happens

Before each model step, Agent Lab counts the serialized messages and the effective tool definitions. Native definitions are counted in the tools field and JSON-mode definitions in the system message. It normally starts compacting when the input exceeds 85% of the local character limit or exceeds the model's estimated input allowance. While selecting history it initially sets aside up to 512 output tokens, capped at a quarter of a small model window. After selecting the input it can use the remaining space up to the applicable output ceiling.

| Setting | How Agent Lab uses it |
| --- | --- |
| **Local character limit** | The installation's **max_context_chars** bounds the serialized working input. |
| **Model context window** | A reported or entered window guides how much input and output fit together. Automatic mode fits the ordinary request to the prepared input and deployment limits. Manual mode respects the chosen output budget. The receipt reports the allowance actually requested. The endpoint's tokenizer determines actual usage. |
| **Unreported model capacity** | Agent Lab uses the local character limit. A specific context-length rejection from the endpoint can trigger one smaller retry of the model step. |

Each handoff records a bounded account of earlier work and keeps recent exchanges. The latest user request stays intact. If you pause a goal to give Agent Lab a restriction or correction, its next rounds retain your latest substantive message in full. The **/goal resume** command remains visible in the transcript and the runtime distinguishes it from those instructions. The runtime supplies the current role, tool list, selected Skills and goal state from their normal sources. Tool errors and approval outcomes in a handoff describe the earlier task and target. Inspect the current turn's **context_prepared** event for the actual tool mode and tool names.

When sufficient space is available, Agent Lab asks the selected model for a short handoff using an ordinary tool-free Chat Completions request. This request sees bounded historical excerpts and the prior checkpoint. Its response budget is capped at 512 tokens. The offline provider, an unavailable or malformed summary response, and a provider-limit retry use excerpts of the original conversation. Operators can customize the summarizer and the guidance for interpreting a compacted history through the installation's prompt overrides. [Summarizer prompt](../agent_harness/prompts/context-handoff.md) · [Compacted history guidance](../agent_harness/prompts/compacted-history.md) · [Role and system prompts](role-prompts.md)

## Tool results and restarts

An internal Goal continuation or resume control keeps the preceding tool exchange available for the next decision. Agent Lab gives fresh results priority over the optional handoff, abbreviating large call arguments first when necessary. After a handoff, a pending exchange can use the remaining input allowance before another reduction. The same local, model and provider limits apply. Reopening a checkpoint can recover a pending exchange from the original transcript without running it again.

When a file read is too large, the preview identifies the starting line, any complete lines shown and where to continue with a narrower range. A partial line stays at the same line number. A single very long line can require a smaller excerpt using an authorized tool.

For a local Goal in the built-in General role, large native tool catalogs can occupy a substantial share of the input window. Agent Lab keeps the full workspace, command, verification and goal definitions in the request and lists other available tools by name. The model can use `load_tool` to request their complete public definitions. The most recent requests take priority, with up to three extra definitions at a time. A definition that rotates out can be requested again. Discovery only changes what the model sees. Execution, validation, role constraints and approvals still apply to each separate tool call. In `context_prepared`, `tool_names` lists the catalog and `offered_tool_names` identifies the definitions sent at the start of that round when this view is active.

After local verification, current goal data includes the receipt and may include a short excerpt of its recorded output. A separate historical command excerpt is a lead for the model, with no independent power to establish success. Resuming a goal checks the current request and project revision again. Deliver the requested answer from valid evidence without replaying completed side effects.

At the proactive threshold, Agent Lab keeps the full request when the planned handoff would consume as much space as it saves. Hard limits still trigger fitting and fallback. Each summarizer call emits one `context_summary_attempt` with an attempt ID, outcome and any reported token counts. Count usage once per attempt, even for failed or unusable responses. A reduction can reference the same ID and repeat those counts for compatibility. Missing usage is unknown.

Agent Lab retains the latest tool request together with its matching results before requesting the next model step. Large results can appear as JSON previews carrying the success or error status and fields such as path, revision, SHA256 or exit code when present. Oversized arguments and reasoning from retained tool exchanges can also be abbreviated. The Activity view and saved chat still refer to the original tool operation. Compaction never dispatches a historical call.

A per-conversation checkpoint records the covered prefix, its digest and the handoff text. Appending messages reuses it. Replacing a covered record invalidates it. Each delegated specialist has a separate checkpoint keyed to its own session. The current turn's role guidance, approval state and execution target follow that chat's normal routing.

In Activity, **context_compacted** shows the trigger, input characters before and after, the number of original records covered, the number carried in the request and the number of tool results previewed. The event includes the summary method and any token counts returned for the auxiliary request. When the current request needs the entire allowance, **handoff_included** is false and the checkpoint remains available for the next step. **context_usage** reports the working request size and token estimate. The provider's **token_usage** event reports the main request's actual counts when available.

If the current instructions, tool definitions, full latest request and required tool exchange leave too little input space, the run reports a context limit in the same chat. A shorter follow-up, a role with fewer tools or preloaded Skills, a larger verified context window or a smaller Max output tokens setting can make room. [Goal controls](goals.md) · [Captured request and persistence tests](../agent_harness/tests/test_context_compaction.py)
