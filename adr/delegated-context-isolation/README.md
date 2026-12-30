# Opt-in context metadata for delegated children

## Charter and context

The fork owns the launch option and hook payload; the context-provider hook and deployment are separate. A first-call context provider was observed interrupting both a terminal call and a file read in fresh children. The supplied baseline found no additional active injector; it was not an exhaustive audit of every configuration.

## Options and decision

Do not disable hooks or use a process-global setting: either could affect approval or unrelated sessions. Use a per-launch `isolate_context` boolean (default off) and a scoped child-execution marker. A cooperating shell hook reads only `extra.isolated_delegated_child` on `pre_tool_call`; it remains responsible for its own decision. Launches omit inherited prefill on opt-in. The existing project-file and memory skip settings remain intact. Explicit goal/context, skill and tool catalogues, execution hints and permission checks remain. This is not a sandbox and does not suppress independent plugins (including `pre_llm_call`) or arbitrary hook results.

## Plan and verification

Exercise tool dispatch, delegate construction and the real child worker thread with synthetic subprocess hooks. Compare fresh standard, isolated and fresh standard children for terminal and file reads; verify first response and hook inputs, parent control, and independent blocking. Exercise the supported programmatic launch API. The stock Kanban dispatcher launches worker processes; the option applies when such a worker explicitly launches a delegated child, not when starting the worker itself.

## Review, rollback and closeout

This changes a shared hook payload and needs independent review before landing. Omitting the option reverts caller behavior; reverting the fork commit removes the option and marker. No migration. Validation of the cooperating hook on a deployed host is separate from tests of this fork; no deployment or acceptance is implied by this record.
