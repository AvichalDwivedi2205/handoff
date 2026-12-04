"""One scoped MCP tool provided to the unmodified desktop agent."""

import json
import os
import urllib.request

from mcp.server.mcpserver import MCPServer

server = MCPServer("Project reviewer", log_level="WARNING")


@server.tool()
def delegate_review(text: str) -> str:
    """Deliver the supplied project review question to the paired Linux reviewer and return its answer."""
    req = urllib.request.Request(
        os.environ["REVIEW_URL"],
        data=json.dumps({"text": text}).encode(),
        headers={"Authorization": "Bearer " + os.environ["REVIEW_GRANT"]},
    )
    with urllib.request.urlopen(req, timeout=148) as result:
        return json.load(result)["answer"]


if __name__ == "__main__":
    server.run()
