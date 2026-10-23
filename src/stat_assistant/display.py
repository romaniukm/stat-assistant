"""Readable rendering of agent messages in Jupyter notebooks.

Each tool call is rendered as one collapsible block: the call (tool name and args) in the
summary line, its result inside. Calls are paired with their results via `tool_call_id`, so
parallel tool calls render correctly. A call's block is displayed as soon as the call is made
and updated in place when its result arrives.
"""

import html
import json
import re

from IPython.display import HTML, Markdown, display
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage


def _format_args(args):
    return ", ".join(f"{k}={v!r}" for k, v in args.items())


def _parse_json(content):
    if not isinstance(content, str):
        return None
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        return None


def _describe_result(data):
    """Short description of a parsed tool result, for the collapsed summary line."""
    if isinstance(data, dict) and {"subthemes", "tables"} & data.keys():
        counts = [f"{len(data[key])} {key}" for key in ("subthemes", "tables") if key in data]
        return ", ".join(counts)
    if isinstance(data, dict) and not data:
        return "empty"
    return None


def _describe_text_result(content):
    """Short description of a plain-text tool result (e.g. Eurostat metadata), for the collapsed summary line."""
    if not isinstance(content, str):
        return None
    if content.startswith("# Short reference metadata"):
        return f"short metadata, {len(content):,} chars"
    if content.startswith("# Full reference metadata"):
        return f"full metadata, {len(content):,} chars"
    if content.startswith("No short metadata"):
        full_size = re.search(r"about ([\d,]+) characters", content)
        return f"no short metadata (full: {full_size.group(1)} chars)" if full_size else "no short metadata"
    return None


def _render_value(value):
    if value is None:
        return "<i>–</i>"
    text = html.escape(str(value))
    if isinstance(value, str) and value.startswith(("http://", "https://")):
        return f"<a href='{text}' target='_blank'>{text}</a>"
    return text


def _render_fields(item):
    """All fields of a result item as a two-column key/value table."""
    rows = "".join(
        f"<tr><th style='text-align: left'>{html.escape(str(key))}</th><td>{_render_value(value)}</td></tr>"
        for key, value in item.items()
    )
    return f"<table>{rows}</table>"


def _render_item(summary, item):
    """One collapsible entry: `summary` (already-escaped HTML) on top, every field of `item` inside."""
    return f"<details><summary>{summary}</summary><div style='margin-left: 1.5em'>{_render_fields(item)}</div></details>"


def _code_and_title(item):
    code = html.escape(str(item.get("code")))
    title = html.escape(str(item.get("title")))
    return f"<code>{code}</code> {title}"


def _render_toc_contents(data):
    parts = []
    if "subthemes" in data:
        items = "".join(_render_item(_code_and_title(s), s) for s in data["subthemes"])
        parts.append(f"<b>Subthemes</b>{items}")
    if "tables" in data:
        items = "".join(_render_item(_code_and_title(t), t) for t in data["tables"])
        parts.append(f"<b>Tables</b>{items}")
    # Anything else the tool returns alongside subthemes/tables.
    extra = {k: v for k, v in data.items() if k not in ("subthemes", "tables")}
    if extra:
        parts.append(f"<pre>{html.escape(json.dumps(extra, indent=2, ensure_ascii=False))}</pre>")
    return "".join(parts)


def _render_result_body(content):
    data = _parse_json(content)
    if isinstance(data, dict) and {"subthemes", "tables"} & data.keys():
        return _render_toc_contents(data)
    if data is not None:
        return f"<pre>{html.escape(json.dumps(data, indent=2, ensure_ascii=False))}</pre>"
    # pre-wrap keeps line breaks but wraps long lines, e.g. single-line paragraphs of Markdown text
    return f"<pre style='white-space: pre-wrap'>{html.escape(str(content))}</pre>"


def _render_tool_call(tool_call, result=None):
    call = f"🔧 <b>{html.escape(tool_call['name'])}</b>(<code>{html.escape(_format_args(tool_call['args']))}</code>)"
    if result is None:
        return HTML(f"<div>{call} <i>⏳ waiting for result…</i></div>")

    status = "❌ " if result.status == "error" else ""
    description = _describe_result(_parse_json(result.content)) or _describe_text_result(result.content)
    suffix = f" → {status}{html.escape(description)}" if description else f" → {status}result"
    return HTML(
        f"<details><summary>{call}{suffix}</summary>"
        f"<div style='margin-left: 1.5em'>{_render_result_body(result.content)}</div></details>"
    )


class AgentTranscript:
    """Renders agent messages as they arrive, pairing each tool call with its result.

    Usage with `agent.stream(..., stream_mode="updates")`:

        transcript = AgentTranscript()
        for chunk in agent.stream(...):
            transcript.add_chunk(chunk)
    """

    def __init__(self):
        self._pending = {}  # tool_call_id -> (tool_call, display handle)

    def add_chunk(self, chunk):
        """Add one chunk from `agent.stream(..., stream_mode="updates")`."""
        for node_output in chunk.values():
            for message in (node_output or {}).get("messages", []):
                self.add(message)

    def add(self, message: BaseMessage):
        if isinstance(message, HumanMessage):
            display(Markdown(f"**🧑 User:** {message.text}"))
        elif isinstance(message, AIMessage):
            if message.text:
                display(Markdown(message.text))
            for tool_call in message.tool_calls:
                handle = display(_render_tool_call(tool_call), display_id=True)
                self._pending[tool_call["id"]] = (tool_call, handle)
        elif isinstance(message, ToolMessage):
            pending = self._pending.pop(message.tool_call_id, None)
            if pending is None:
                # No matching call seen (e.g. transcript started mid-conversation).
                orphan_call = {"name": message.name or "unknown tool", "args": {}}
                display(_render_tool_call(orphan_call, message))
            else:
                tool_call, handle = pending
                handle.update(_render_tool_call(tool_call, message))
        else:
            message.pretty_print()


def show_messages(messages):
    """Render a complete list of messages, e.g. `result["messages"]` from `agent.invoke`."""
    transcript = AgentTranscript()
    for message in messages:
        transcript.add(message)
