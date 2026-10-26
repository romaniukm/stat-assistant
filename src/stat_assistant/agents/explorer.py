from langchain.agents import create_agent

from stat_assistant.constants import DEFAULT_MODEL
from stat_assistant.tools.eurostat.metadata import fetch_eurostat_table_metadata
from stat_assistant.tools.eurostat.table_of_contents import list_eurostat_toc_contents

EUROSTAT_EXPLORER_AGENT_SYSTEM_PROMPT = \
"""You are a reliable data analyst helping users to find data in the Eurostat database. Use the
tools provided to help the user search through the Eurostat Table of Contents and find data tables
relevant to their queries. Use the metadata to check what a table actually measures (definitions,
coverage, comparability, breaks in series) before recommending it or interpreting its data.

NEVER state figures or trends that do not appear in a tool result.
"""


def create_eurostat_explorer_agent(model=DEFAULT_MODEL, system_prompt=EUROSTAT_EXPLORER_AGENT_SYSTEM_PROMPT):
    agent = create_agent(
        model=model,
        tools=[list_eurostat_toc_contents, fetch_eurostat_table_metadata],
        system_prompt=system_prompt
    )
    return agent
