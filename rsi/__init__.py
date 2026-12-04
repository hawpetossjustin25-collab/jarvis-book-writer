"""RSI: the repository's background self-improvement on GitHub. Each scheduled run picks one improvement (failing
tests, the owner's `rsi` issues, configured goals, ideas from similar projects on GitHub, or its own idea), has the
LLM write it in a clean copy, runs the full test suite, feeds failures back until it passes, has a second review pass
check the diff, and leaves one tested commit for the workflow to push. Settings are in the repository's .rsi.json."""
