# Jarvis Sub-agent Harness

Job: `scout:bytedance/deer-flow`. Written by the RSI before any code; it builds one stage per round and ticks it off here.

## What it is

A hierarchical task delegation system that allows Jarvis to spawn specialized sub-agents for long-horizon tasks (like deep research, complex code fixing, or multi-chapter book architecture). Inspired by DeerFlow's super agent harness, this feature introduces a Message Gateway for inter-agent communication and a SubAgentHarness to manage the lifecycle, tool restrictions, and context of child agents. The user will see sub-agents appearing as background tasks in the 'Tell Jarvis' queue, with their progress and findings reported back to the main chat or voice session as they complete sub-goals.

## Code structure

The implementation introduces a communication layer and an execution harness for sub-agents. 

1. `jarvis_books/llm/gateway.py`: Implements the `MessageGateway`, a central hub for routing messages between the parent Jarvis and its sub-agents. It handles message persistence and event-driven updates.
2. `jarvis_books/llm/harness.py`: Implements the `SubAgentHarness`, which wraps the `Brain` and a restricted `ToolBox`. It manages the sub-agent's execution loop, state, and termination conditions.
3. `jarvis_books/assistant/subagent_tools.py`: Adds tools like `spawn_subagent`, `subagent_status`, and `subagent_stop` to the main assistant's toolset.
4. `jarvis_books/llm/schema.py`: Updated to include `SubAgentTask` and `SubAgentMessage` schemas.
5. `jarvis_books/studio.py`: Integrated to own the `MessageGateway` and manage active harnesses.

## How the code is written

1. Every sub-agent spawn (`spawn_subagent`) must be a `SYSTEM` level action in `permissions.py`, requiring an explicit 'yes' from the user.
2. Sub-agents must use the adaptive engine (`llm/brain.py`) and respect the same rate limits and quotas as the main assistant.
3. Tool restrictions: Sub-agents are initialized with a subset of tools (e.g., a 'Researcher' sub-agent cannot use `delete_book` or `install_upgrade`).
4. No secrets: API keys must remain in the DPAPI-sealed keystore and never be passed in plain text to sub-agents.
5. Persistence: Sub-agent tasks and their message history must be stored in the `library.db` or a dedicated `subagents.db` to survive restarts.
6. Error handling: If a sub-agent fails, it must report the error to the parent via the gateway rather than crashing the main process.

## Build stages

- [x] **Stage 1: Message Gateway and Schemas**
  - Build: Define the `SubAgentMessage` and `SubAgentTask` schemas in `llm/schema.py`. Implement the `MessageGateway` in `llm/gateway.py` to handle message routing and storage.
  - Files: `jarvis_books/llm/schema.py`, `jarvis_books/llm/gateway.py`
  - Tests: tests/test_subagents.py:test_gateway_routing, tests/test_subagents.py:test_message_persistence
- [ ] **Stage 2: Sub-agent Harness Core**
  - Build: Implement the `SubAgentHarness` in `llm/harness.py`. This class will manage the execution loop of a sub-agent, including tool calling and state management, using the existing `Brain` and `ToolBox` infrastructure.
  - Files: `jarvis_books/llm/harness.py`
  - Tests: tests/test_subagents.py:test_harness_execution_loop, tests/test_subagents.py:test_harness_tool_restriction
- [ ] **Stage 3: Sub-agent Tools and Permissions**
  - Build: Create `assistant/subagent_tools.py` with the `spawn_subagent` tool. Update `assistant/permissions.py` to include the new tools at the `SYSTEM` level. Integrate the harness into `Studio`.
  - Files: `jarvis_books/assistant/subagent_tools.py`, `jarvis_books/assistant/permissions.py`, `jarvis_books/studio.py`
  - Tests: tests/test_subagents.py:test_spawn_subagent_tool, tests/test_permissions.py:test_subagent_permission_gate
- [ ] **Stage 4: UI and Queue Integration**
  - Build: Update the 'Tell Jarvis' queue (`insaneprime/work.py`) to support sub-agent tasks. Add a status display for active sub-agents in `ui/tell_panel.py`.
  - Files: `jarvis_books/insaneprime/work.py`, `jarvis_books/ui/tell_panel.py`
  - Tests: tests/test_jarvis_work.py:test_subagent_task_in_queue, tests/test_gui.py:test_subagent_status_ui

<!-- rsi-doc {"id": "scout:bytedance/deer-flow", "goal": "Study bytedance/deer-flow (An open-source long-horizon SuperAgent harness that researches, codes, and creates. With the help of sandboxes, memories, tools, skill, subagents and message gateway, it handles different levels of tasks that could take minutes to hours.) and build the single most useful feature or technique it has that Jarvis Book Writer lacks, fitted to this project. Its licence (MIT) allows copying code: you may read its files and adapt them; list every file you copied from in copied_from as owner/repo:path.", "title": "Jarvis Sub-agent Harness", "what": "A hierarchical task delegation system that allows Jarvis to spawn specialized sub-agents for long-horizon tasks (like deep research, complex code fixing, or multi-chapter book architecture). Inspired by DeerFlow's super agent harness, this feature introduces a Message Gateway for inter-agent communication and a SubAgentHarness to manage the lifecycle, tool restrictions, and context of child agents. The user will see sub-agents appearing as background tasks in the 'Tell Jarvis' queue, with their progress and findings reported back to the main chat or voice session as they complete sub-goals.", "structure": "The implementation introduces a communication layer and an execution harness for sub-agents. \n\n1. `jarvis_books/llm/gateway.py`: Implements the `MessageGateway`, a central hub for routing messages between the parent Jarvis and its sub-agents. It handles message persistence and event-driven updates.\n2. `jarvis_books/llm/harness.py`: Implements the `SubAgentHarness`, which wraps the `Brain` and a restricted `ToolBox`. It manages the sub-agent's execution loop, state, and termination conditions.\n3. `jarvis_books/assistant/subagent_tools.py`: Adds tools like `spawn_subagent`, `subagent_status`, and `subagent_stop` to the main assistant's toolset.\n4. `jarvis_books/llm/schema.py`: Updated to include `SubAgentTask` and `SubAgentMessage` schemas.\n5. `jarvis_books/studio.py`: Integrated to own the `MessageGateway` and manage active harnesses.", "rules": "1. Every sub-agent spawn (`spawn_subagent`) must be a `SYSTEM` level action in `permissions.py`, requiring an explicit 'yes' from the user.\n2. Sub-agents must use the adaptive engine (`llm/brain.py`) and respect the same rate limits and quotas as the main assistant.\n3. Tool restrictions: Sub-agents are initialized with a subset of tools (e.g., a 'Researcher' sub-agent cannot use `delete_book` or `install_upgrade`).\n4. No secrets: API keys must remain in the DPAPI-sealed keystore and never be passed in plain text to sub-agents.\n5. Persistence: Sub-agent tasks and their message history must be stored in the `library.db` or a dedicated `subagents.db` to survive restarts.\n6. Error handling: If a sub-agent fails, it must report the error to the parent via the gateway rather than crashing the main process.", "stages": [{"name": "Message Gateway and Schemas", "build": "Define the `SubAgentMessage` and `SubAgentTask` schemas in `llm/schema.py`. Implement the `MessageGateway` in `llm/gateway.py` to handle message routing and storage.", "files": ["jarvis_books/llm/schema.py", "jarvis_books/llm/gateway.py"], "tests": "tests/test_subagents.py:test_gateway_routing, tests/test_subagents.py:test_message_persistence"}, {"name": "Sub-agent Harness Core", "build": "Implement the `SubAgentHarness` in `llm/harness.py`. This class will manage the execution loop of a sub-agent, including tool calling and state management, using the existing `Brain` and `ToolBox` infrastructure.", "files": ["jarvis_books/llm/harness.py"], "tests": "tests/test_subagents.py:test_harness_execution_loop, tests/test_subagents.py:test_harness_tool_restriction"}, {"name": "Sub-agent Tools and Permissions", "build": "Create `assistant/subagent_tools.py` with the `spawn_subagent` tool. Update `assistant/permissions.py` to include the new tools at the `SYSTEM` level. Integrate the harness into `Studio`.", "files": ["jarvis_books/assistant/subagent_tools.py", "jarvis_books/assistant/permissions.py", "jarvis_books/studio.py"], "tests": "tests/test_subagents.py:test_spawn_subagent_tool, tests/test_permissions.py:test_subagent_permission_gate"}, {"name": "UI and Queue Integration", "build": "Update the 'Tell Jarvis' queue (`insaneprime/work.py`) to support sub-agent tasks. Add a status display for active sub-agents in `ui/tell_panel.py`.", "files": ["jarvis_books/insaneprime/work.py", "jarvis_books/ui/tell_panel.py"], "tests": "tests/test_jarvis_work.py:test_subagent_task_in_queue, tests/test_gui.py:test_subagent_status_ui"}], "done": 1} -->
