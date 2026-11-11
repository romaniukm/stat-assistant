"""Readable rendering of agent messages in Jupyter notebooks.

Each tool call is rendered as one collapsible block: the call (tool name and args) in the
summary line, its result inside. Calls are paired with their results via `tool_call_id`, so
parallel tool calls render correctly. While streaming, a short line is shown as soon as a call
is made, and the block follows when its result arrives. Outputs are only ever added, never
updated in place.
"""

import html
import json
import re
from pathlib import Path

from IPython.display import HTML, Markdown, display
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

# Longest message from a tool shown on the collapsed summary line
MAX_SUMMARY_MESSAGE_LENGTH = 100


def _format_args(args):
    return ", ".join(f"{k}={v!r}" for k, v in args.items())


def _parse_json(content):
    if not isinstance(content, str):
        return None
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        return None


def _describe_toc_contents(data):
    counts = [f"{len(data[key])} {key}" for key in ("subthemes", "tables") if key in data]
    if not counts:
        return "empty"
    return ", ".join(counts)


def _describe_dimensions(data):
    dimensions = data["dimensions"]
    if len(dimensions) > 1:
        return f"{len(dimensions)} dimensions"
    dimension = dimensions[0]
    if "matches" in dimension:
        return f"{dimension['name']}: {dimension['matches']} of {dimension['count']} values match"
    return f"{dimension['name']}: {dimension['count']} values"


def _describe_fetched_data(data):
    time_range = data["time_range"]
    return f"{data['handle']}: {data['rows']:,} rows, {time_range['first']} to {time_range['last']}"


def _describe_text_result(content):
    """Short description of a plain-text tool result (e.g. Eurostat metadata), for the collapsed summary line."""
    if content.startswith("# Short reference metadata"):
        return f"short metadata, {len(content):,} chars"
    if content.startswith("# Full reference metadata"):
        return f"full metadata, {len(content):,} chars"
    if content.startswith("No short metadata"):
        full_size = re.search(r"about ([\d,]+) characters", content)
        return f"no short metadata (full: {full_size.group(1)} chars)" if full_size else "no short metadata"
    chart = re.match(r"(\w+) chart saved to (.+)", content)
    if chart:
        return f"{chart.group(1).lower()} chart, {Path(chart.group(2)).name}"
    # Anything else is a message from the tool, such as a refused request, which should be noticeable when collapsed
    # strip() first, so that a message starting with a blank line isn't summarised as nothing
    first_line = content.strip().split("\n")[0]
    if len(first_line) > MAX_SUMMARY_MESSAGE_LENGTH:
        return first_line[:MAX_SUMMARY_MESSAGE_LENGTH] + "…"
    return first_line


def _result_text(content):
    """The text of a tool result, which is either a string or a list of content blocks (text, images).

    Blocks that aren't text are left out here; images are picked out by _result_images.
    """
    if isinstance(content, str):
        return content
    texts = []
    for block in content:
        if isinstance(block, str):
            texts.append(block)
        elif isinstance(block, dict) and block.get("type") == "text":
            texts.append(str(block.get("text", "")))
    return "\n".join(texts)


def _result_base64_images(content):
    """The images in a tool result, e.g. a chart, as data URIs.

    Only images included in the result itself (base64) are picked out; any other kind is left out.
    """
    if isinstance(content, str):
        return []
    images = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "image" and "base64" in block:
            mime_type = block.get("mime_type", "image/png")
            images.append(f"data:{mime_type};base64,{block['base64']}")
    return images


def _render_value(value):
    if value is None:
        return "<i>–</i>"
    if isinstance(value, dict):
        return _render_fields(value)
    if isinstance(value, list):
        return ", ".join(_render_value(item) for item in value)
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


def _render_dimensions(data):
    parts = [f"<p>{_code_and_title(data)}</p>"]
    for dimension in data["dimensions"]:
        name = html.escape(dimension["name"])
        label = html.escape(str(dimension["label"]))
        summary = f"<code>{name}</code> {label} ({dimension['count']} values)"
        fields = {key: value for key, value in dimension.items() if key not in ("name", "label", "count")}
        parts.append(_render_item(summary, fields))
    parts.append(f"<p>Max rows the whole dataset could have: {data['max_rows']:,}</p>")
    return "".join(parts)


def _render_preview_table(preview):
    header = "".join(f"<th>{html.escape(column)}</th>" for column in preview["columns"])
    rows = []
    for row in preview["rows"]:
        cells = "".join(f"<td>{_render_value(value)}</td>" for value in row)
        rows.append(f"<tr>{cells}</tr>")
    return f"<table><tr>{header}</tr>{''.join(rows)}</table>"


def _render_fetched_data(data):
    parts = [f"<p>{_code_and_title(data)}</p>"]
    if "preview_note" in data:
        parts.append(f"<p><i>{html.escape(data['preview_note'])}</i></p>")
    parts.append(_render_preview_table(data["preview"]))
    shown_above = ("code", "title", "preview", "preview_note")
    other_fields = {key: value for key, value in data.items() if key not in shown_above}
    parts.append(_render_item("Details", other_fields))
    return "".join(parts)


def _render_plain(text, data):
    """A result shown as it is: JSON indented, other text as written."""
    if data is not None:
        return f"<pre>{html.escape(json.dumps(data, indent=2, ensure_ascii=False))}</pre>"
    # pre-wrap keeps line breaks but wraps long lines, e.g. single-line paragraphs of Markdown text
    return f"<pre style='white-space: pre-wrap'>{html.escape(text)}</pre>"


# How to summarise and show each tool's result, by tool name: (describe, render), both taking the parsed JSON.
# Results of tools not listed here, and results that aren't a JSON object (e.g. a refused request), are shown plainly.
TOOL_RENDERERS = {
    "list_eurostat_toc_contents": (_describe_toc_contents, _render_toc_contents),
    "describe_eurostat_dimensions": (_describe_dimensions, _render_dimensions),
    "fetch_eurostat_data": (_describe_fetched_data, _render_fetched_data),
}
# What a renderer raises when a result doesn't have the shape it expects, e.g. after a tool's output changes
RESULT_SHAPE_ERRORS = (KeyError, IndexError, TypeError, ValueError, AttributeError)


def _describe_result(tool_name, text, data, images):
    """Short description of a tool result, for the collapsed summary line."""
    if tool_name in TOOL_RENDERERS and isinstance(data, dict):
        describe, _ = TOOL_RENDERERS[tool_name]
        try:
            return describe(data)
        except RESULT_SHAPE_ERRORS:
            return "result in an unexpected shape"
    if data is not None:
        return "JSON result"
    if text.strip():
        return _describe_text_result(text)
    if len(images) == 1:
        return "image"
    if images:
        return f"{len(images)} images"
    return "empty result"


def _render_result_body(tool_name, text, data, images):
    """The result inside the expanded block: rendered for its tool if possible, otherwise as it is, then any images."""
    if tool_name in TOOL_RENDERERS and isinstance(data, dict):
        _, render = TOOL_RENDERERS[tool_name]
        try:
            body = render(data)
        except RESULT_SHAPE_ERRORS as error:
            # Show the result plainly rather than raise, which would stop the whole transcript
            message = f"<p><i>Couldn't render this result ({html.escape(repr(error))}), so here it is as it is:</i></p>"
            body = message + _render_plain(text, data)
    else:
        body = _render_plain(text, data)
    # Images are added here, whichever way the rest was rendered, so that no renderer can leave them out
    for image in images:
        body += f"<img src='{html.escape(image)}' style='max-width: 100%'>"
    return body


def _render_tool_call(tool_call, result=None):
    call = f"🔧 <b>{html.escape(tool_call['name'])}</b>(<code>{html.escape(_format_args(tool_call['args']))}</code>)"
    if result is None:
        # Stays in the transcript after the result arrives, so it says what happened rather than "waiting"
        return HTML(f"<div>{call} <i>⏳ called</i></div>")

    text = _result_text(result.content)
    data = _parse_json(text)
    images = _result_base64_images(result.content)
    if result.status == "error":
        status_emoji = "❌ "
    else:
        status_emoji = ""
    description = _describe_result(tool_call["name"], text, data, images)
    # A chart is what the user asked to see, so it starts expanded rather than hidden behind a click
    opening_tag = "<details open>" if images else "<details>"
    return HTML(
        f"{opening_tag}<summary>{call} → {status_emoji}{html.escape(description)}</summary>"
        f"<div style='margin-left: 1.5em'>{_render_result_body(tool_call['name'], text, data, images)}</div></details>"
    )


class AgentTranscript:
    """Renders agent messages as they arrive, pairing each tool call with its result.

    Usage with `agent.stream(..., stream_mode="updates")`:

        transcript = AgentTranscript()
        for chunk in agent.stream(...):
            transcript.add_chunk(chunk)

    Each tool call gets a short line as soon as it is made, then a block when its result arrives.

    answered_call_ids: IDs of tool calls whose results are known to follow, so they don't need the short line
    first. Used by show_messages, which has the whole conversation; empty while streaming.
    """

    def __init__(self, answered_call_ids=()):
        self._answered_call_ids = set(answered_call_ids)
        self._pending = {}  # tool_call_id -> tool_call, for calls whose result hasn't arrived yet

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
                if tool_call["id"] not in self._answered_call_ids:
                    display(_render_tool_call(tool_call))
                self._pending[tool_call["id"]] = tool_call
        elif isinstance(message, ToolMessage):
            tool_call = self._pending.pop(message.tool_call_id, None)
            if tool_call is None:
                # No matching call seen (e.g. transcript started mid-conversation).
                tool_call = {"name": message.name or "unknown tool", "args": {}}
            display(_render_tool_call(tool_call, message))
        else:
            message.pretty_print()


def show_messages(messages):
    """Render a complete list of messages, e.g. `result["messages"]` from `agent.invoke`."""
    # Calls with a result in the list are shown once, as a block where the result is; any other call gets its
    # short line in its own place, so the transcript stays in order
    answered = {message.tool_call_id for message in messages if isinstance(message, ToolMessage)}
    transcript = AgentTranscript(answered_call_ids=answered)
    for message in messages:
        transcript.add(message)
