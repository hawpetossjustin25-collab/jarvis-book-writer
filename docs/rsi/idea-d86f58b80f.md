# Integrate Researcher Findings into Book Writing Pipeline

Job: `idea:d86f58b80f`. Written by the RSI before any code; it builds one stage per round and ticks it off here.

## What it is

This change integrates the background researcher's findings into the book writing process. When Jarvis plans a book, outlines chapters, or writes scenes, he will now automatically search for and include relevant research gathered in the Research tab. This ensures that non-fiction books are factually accurate and fiction books are grounded in real-world details, significantly improving the overall quality of the generated manuscripts.

## Code structure

The integration involves four main components: the Researcher, the ContextBuilder, the WritingPipeline, and the AI prompts. 

1. `jarvis_books/research.py`: Add a `search_findings` method to the `Researcher` class to retrieve findings relevant to a specific query.
2. `jarvis_books/memory/context.py`: Update `ContextBuilder` to accept a `Researcher` instance and include a new `get_research_context` method. Update `build_context` to incorporate research findings.
3. `jarvis_books/writer/pipeline.py`: Update the `WritingPipeline` to pass the researcher to the `ContextBuilder` and ensure research is prepended to Architect/Outliner prompts and included in ScenePlanner/Writer contexts.
4. `jarvis_books/writer/prompts.py`: Update the agent prompts to explicitly mention and utilize the provided research findings.

## How the code is written

1. Follow the existing multi-agent pipeline structure (Architect -> Outliner -> ScenePlanner -> Writer).
2. Ensure the `Researcher` integration is optional and fails gracefully if no researcher is provided (e.g., in some test environments).
3. Use keyword-based search for research findings to ensure relevance to the current topic/scene.
4. Maintain the 'prepending' rule for Architect and Outliner as requested, while using context injection for ScenePlanner and Writer.
5. All changes must be covered by tests, specifically verifying that research findings actually reach the AI agents.

## Build stages

- [x] **Stage 1: Research Retrieval**
  - Build: Implement `search_findings(query, limit=5)` in the `Researcher` class within `jarvis_books/research.py`. This method should search the `research_findings` table for content matching the query terms.
  - Files: `jarvis_books/research.py`
  - Tests: tests/test_research.py
- [x] **Stage 2: Context Builder Update**
  - Build: Modify `ContextBuilder` in `jarvis_books/memory/context.py` to accept an optional `researcher` in its constructor. Add `get_research_context(query)` to fetch and format findings. Update `build_context` to include research findings when a query or relevant book/chapter info is available.
  - Files: `jarvis_books/memory/context.py`
  - Tests: tests/test_memory.py
- [ ] **Stage 3: Pipeline Integration**
  - Build: Update `WritingPipeline` in `jarvis_books/writer/pipeline.py` to pass `studio.researcher` to the `ContextBuilder`. Modify `plan_book` and `outline_book` to prepend research findings to their respective prompts. Update `plan_scenes` and `write_scenes` to pass relevant queries (chapter summaries or scene beats) to `build_context`.
  - Files: `jarvis_books/writer/pipeline.py`
  - Tests: tests/test_writer.py
- [ ] **Stage 4: Prompt Refinement**
  - Build: Update the prompt templates in `jarvis_books/writer/prompts.py` (specifically `ARCHITECT_PROMPT`, `OUTLINER_PROMPT`, `SCENE_PLANNER_PROMPT`, and `WRITER_PROMPT`) to acknowledge and instruct the AI to use the provided research findings.
  - Files: `jarvis_books/writer/prompts.py`
  - Tests: tests/test_writer.py
- [ ] **Stage 5: Verification and End-to-End Test**
  - Build: Add a comprehensive test case in `tests/test_writer.py` that mocks the researcher with specific findings and verifies that these findings are present in the final prompts sent to the brain during a simulated book writing session.
  - Files: `tests/test_writer.py`
  - Tests: tests/test_writer.py

<!-- rsi-doc {"id": "idea:d86f58b80f", "goal": "Integrate the Researcher's findings into the book writing pipeline by updating the ContextBuilder to include relevant research in the context provided to the AI agents (Architect, Outliner, ScenePlanner, and Writer).", "title": "Integrate Researcher Findings into Book Writing Pipeline", "what": "This change integrates the background researcher's findings into the book writing process. When Jarvis plans a book, outlines chapters, or writes scenes, he will now automatically search for and include relevant research gathered in the Research tab. This ensures that non-fiction books are factually accurate and fiction books are grounded in real-world details, significantly improving the overall quality of the generated manuscripts.", "structure": "The integration involves four main components: the Researcher, the ContextBuilder, the WritingPipeline, and the AI prompts. \n\n1. `jarvis_books/research.py`: Add a `search_findings` method to the `Researcher` class to retrieve findings relevant to a specific query.\n2. `jarvis_books/memory/context.py`: Update `ContextBuilder` to accept a `Researcher` instance and include a new `get_research_context` method. Update `build_context` to incorporate research findings.\n3. `jarvis_books/writer/pipeline.py`: Update the `WritingPipeline` to pass the researcher to the `ContextBuilder` and ensure research is prepended to Architect/Outliner prompts and included in ScenePlanner/Writer contexts.\n4. `jarvis_books/writer/prompts.py`: Update the agent prompts to explicitly mention and utilize the provided research findings.", "rules": "1. Follow the existing multi-agent pipeline structure (Architect -> Outliner -> ScenePlanner -> Writer).\n2. Ensure the `Researcher` integration is optional and fails gracefully if no researcher is provided (e.g., in some test environments).\n3. Use keyword-based search for research findings to ensure relevance to the current topic/scene.\n4. Maintain the 'prepending' rule for Architect and Outliner as requested, while using context injection for ScenePlanner and Writer.\n5. All changes must be covered by tests, specifically verifying that research findings actually reach the AI agents.", "stages": [{"name": "Research Retrieval", "build": "Implement `search_findings(query, limit=5)` in the `Researcher` class within `jarvis_books/research.py`. This method should search the `research_findings` table for content matching the query terms.", "files": ["jarvis_books/research.py"], "tests": "tests/test_research.py"}, {"name": "Context Builder Update", "build": "Modify `ContextBuilder` in `jarvis_books/memory/context.py` to accept an optional `researcher` in its constructor. Add `get_research_context(query)` to fetch and format findings. Update `build_context` to include research findings when a query or relevant book/chapter info is available.", "files": ["jarvis_books/memory/context.py"], "tests": "tests/test_memory.py"}, {"name": "Pipeline Integration", "build": "Update `WritingPipeline` in `jarvis_books/writer/pipeline.py` to pass `studio.researcher` to the `ContextBuilder`. Modify `plan_book` and `outline_book` to prepend research findings to their respective prompts. Update `plan_scenes` and `write_scenes` to pass relevant queries (chapter summaries or scene beats) to `build_context`.", "files": ["jarvis_books/writer/pipeline.py"], "tests": "tests/test_writer.py"}, {"name": "Prompt Refinement", "build": "Update the prompt templates in `jarvis_books/writer/prompts.py` (specifically `ARCHITECT_PROMPT`, `OUTLINER_PROMPT`, `SCENE_PLANNER_PROMPT`, and `WRITER_PROMPT`) to acknowledge and instruct the AI to use the provided research findings.", "files": ["jarvis_books/writer/prompts.py"], "tests": "tests/test_writer.py"}, {"name": "Verification and End-to-End Test", "build": "Add a comprehensive test case in `tests/test_writer.py` that mocks the researcher with specific findings and verifies that these findings are present in the final prompts sent to the brain during a simulated book writing session.", "files": ["tests/test_writer.py"], "tests": "tests/test_writer.py"}], "done": 2} -->
