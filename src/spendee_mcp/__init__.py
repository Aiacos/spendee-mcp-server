"""spendee-mcp-server: an unofficial MCP server for Spendee.

Layering (strict, one direction only)::

    tools/  ->  services/  ->  clients/  ->  Spendee HTTP API
       |            |
       +-> models/ <+

``tools`` speaks MCP, ``services`` speaks domain, ``clients`` speaks HTTP.
"""

__version__ = "0.1.0"

__all__ = ["__version__"]
