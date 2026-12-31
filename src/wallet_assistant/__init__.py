"""The application package. LangSmith is switched off here, before anything can import it."""

import os

# langgraph pulls in the LangSmith SDK, which can trace conversations or route model traffic through its
# gateway when the host environment asks for it. Neither may happen here, so every such setting is removed
# before any langchain module is imported.
for _name in [n for n in os.environ if n.startswith(("LANGSMITH_", "LANGCHAIN_"))]:
    del os.environ[_name]
for _name in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2"):
    os.environ[_name] = "false"
