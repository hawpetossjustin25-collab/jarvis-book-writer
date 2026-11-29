"""Agent S (simular-ai/Agent-S, the gui-agents package) inside Jarvis: a computer-use agent that looks at the
screen and clicks, types and runs code. Jarvis hands the conversation to it on request and speaks for it."""
from jarvis_books.agent_s.session import AgentSConfig, AgentSSession, installed
from jarvis_books.agent_s.windows import WindowsController

__all__ = ["AgentSConfig", "AgentSSession", "WindowsController", "installed"]
