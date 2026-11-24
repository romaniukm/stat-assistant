# Stat Assistant

Agentic AI assistant for exploring statistical data

## About

Looking up official statistical data on a particular topic can be a bit of a headache. Although many institutions provide web interfaces for browsing their databases, just looking through the available topics can turn into a challenge for someone unfamiliar with the jargon.

To address this problem, this project makes the databases accessible by AI-based prompting. As a bonus, it is also possible to tell the AI what to do with the data that is found. So for example, you can ask "Retrieve data on wind energy production in France, Germany, Poland and Denmark for each year since 2010 and show it on a chart.", and get a nice chart with a pointer to the data source so that you can check the AI's work.

This project was developed with Claude Code. The file CLAUDE.md is not included in the repo at this point.

## Example

[`examples/eurostat_explorer_agent.ipynb`](examples/eurostat_explorer_agent.ipynb) shows a complete run of the agent on the wind power question above: the tables it searched, the data it fetched, the chart it drew and its final answer. The outputs are saved in the notebook, so you can read it without an API key (but you will need a Gemini API key to run your own queries).

## Development container

The development container passes in your Gemini API key from the `GEMINI_API_KEY` environment variable on the host. Other credentials should stay out of it:

- In VS Code on the host, set **Dev Containers › Git Credential Helper Config Location** to **none** (open Settings and search for "Git Credential Helper Config Location"). Otherwise VS Code forwards your host's Git credentials into the container, and anything running there, including an AI coding agent, could use them, for example to push to your GitHub repositories. Push from the host instead. This is a host setting, so the container configuration can't set it for you.

The container's firewall only allows HTTPS connections to a fixed list of hosts. Adding a host means editing `.devcontainer/init-firewall.sh` and rebuilding the container. The firewall works at the level of addresses, so it can't tell apart different users' content on shared hosts such as GitHub. The DNS server is detected when the container is first started, so switching to a different network may break name lookups until the container is rebuilt.

## Limitations

- No explicit support for combining data across tables. A clever AI may be able to figure out a way to achieve this but the tools included so far only allow for basic filtering.

- Evals are still to be added. 

- The graphics are fairly basic and generated as static images. Interactive graphics are a possible future improvement.

- So far we can plug into [Eurostat](https://ec.europa.eu/eurostat) but extension to other sources using the [SDMX](https://en.wikipedia.org/wiki/SDMX) standard may be possible with some additional development.

*NOTE: This is a hobby project so it is likely to contain software bugs. It is also based on AI, so it may hallucinate, misrepresent data or generate confusing content. Do not use for anything important and make sure to check the results with reliable data sources. This project is not affiliated with or endorsed by Eurostat.*
