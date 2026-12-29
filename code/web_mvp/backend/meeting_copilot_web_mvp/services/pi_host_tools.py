"""Tool allowlists for each independent Pi bridge task."""
from .pi_copilot_tools import COPILOT_TOOLS

TRANSCRIPT_TOOLS = frozenset({"search_prior_evidence", "read_transcript_span"})
PROJECT_TOOLS = frozenset({"search_project_documents", "read_project_state"})


def host_tool_policy(context):
    mode = context.get("task_mode")
    if mode == "meeting_preparation":
        return PROJECT_TOOLS | {"submit_preparation_brief"}, 5
    if mode == "memory_reconcile":
        return {"propose_memory_update"}, 3
    if mode == "project_reconcile":
        return PROJECT_TOOLS | {"propose_project_changes"}, 6
    if context.get("coach_profile") == "copilot_v2":
        return COPILOT_TOOLS, 2
    return PROJECT_TOOLS | TRANSCRIPT_TOOLS, 4


def transcript_tool(registry, name, arguments):
    if name == "search_prior_evidence":
        if set(arguments) - {"query", "max_results", "include_neighbors"}:
            raise ValueError("invalid search arguments")
        kwargs = {"limit": arguments.get("max_results", 4)}
        if arguments.get("include_neighbors") is True:
            kwargs["include_neighbors"] = True
        return registry.search(arguments.get("query"), **kwargs)
    if set(arguments) - {"segment_id", "before", "after"}:
        raise ValueError("invalid span arguments")
    return registry.read_span(
        arguments.get("segment_id"),
        before=arguments.get("before", 1),
        after=arguments.get("after", 1),
    )
