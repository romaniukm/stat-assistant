"""The filters argument shared by fetch_eurostat_data and plot_eurostat_data.

Filters are a list of {"dimension": ..., "codes": [...]} items rather than a {dimension: codes} mapping, because
Gemini's function schemas can't describe a mapping with arbitrary keys: langchain_google_genai turns one into an
object with no properties, which the model can't fill in. A list of items with fixed fields converts cleanly.
"""

import json

from pydantic import BaseModel, Field


class DimensionFilter(BaseModel):
    """The codes to keep for one dimension."""

    dimension: str = Field(description='The dimension\'s name, e.g. "geo".')
    codes: list[str] = Field(description='The codes to keep, e.g. ["DE", "FR"].')


def filters_by_dimension(filters):
    """The filters as a {dimension: codes} mapping, which is easier to work with inside the tools.

    The items can be DimensionFilter objects (what a tool receives from the agent) or plain dicts with the same
    keys (e.g. when a tool's function is called directly from a notebook). Codes for a dimension that is listed
    more than once are combined.
    """
    result = {}
    for item in filters or []:
        if isinstance(item, DimensionFilter):
            dimension = item.dimension
            codes = item.codes
        else:
            dimension = item["dimension"]
            codes = item["codes"]
        if isinstance(codes, str):
            codes = [codes]
        if dimension not in result:
            result[dimension] = []
        result[dimension].extend(codes)
    return result


def format_filters(codes_by_dimension):
    """A {dimension: codes} mapping written the way the tools accept filters, for examples in messages to the agent."""
    items = [{"dimension": dimension, "codes": codes} for dimension, codes in codes_by_dimension.items()]
    return json.dumps(items, ensure_ascii=False)
