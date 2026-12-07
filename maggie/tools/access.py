"""Let the user manage Maggie's permissions by voice.

The AI can ask the user for access (the user still has to say yes) and can turn access off,
but it can never grant access to itself."""
from .. import permissions
from ..registry import tool

_CATS = [c for c in permissions.CATEGORIES if c not in ("apps", "info", "personal")]


@tool("Ask the user to allow something Maggie isn't allowed to do yet (the user answers yes, always or no). "
      "Use when the user says things like 'you can access my files' or 'allow screen control'.",
      {"category": {"type": "string", "enum": _CATS}}, ["category"])
def request_permission(category: str):
    # Handled specially by the brain, which asks the user. This body is never used directly.
    return "Error: this tool must be run by Maggie's brain."


@tool("Turn off one of Maggie's permissions, e.g. when the user says 'stop accessing my files'.",
      {"category": {"type": "string", "enum": _CATS}}, ["category"])
def revoke_permission(category: str):
    permissions.revoke(category)
    return f"Done. I won't {permissions.CATEGORIES[category][2]} any more unless you allow it again."


@tool("Show what Maggie is allowed to do (allow, ask or deny for each kind of action).")
def permission_status():
    return {f"{k}: {permissions.CATEGORIES[k][2]}": v for k, v in permissions.status().items()}
