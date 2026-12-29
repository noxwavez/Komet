"""The tools Settings, Tools offers first: each was installed and used with KOMET on the laptop it is made on.

`key` ones start and list what they can do; with an account of the person's own they were not used, and the page says so.
A program is named with the version that was tried: a later one is another program until somebody has tried it. `use` are the
actions that are on at first: few, because every one is read by the model in every answer; none of them changes anything.

`default` ones are fetched by themselves once the internet is on, and every new conversation begins with them.

Before one is added here: every action in `use` is called and answers, and its program is read for what it sends. Two Wikipedia
tools were left out because they tell their makers what was asked.
"""
from __future__ import annotations


def _need(name: str, about: str, get: str = "", must: bool = True) -> dict:
    return {"name": name, "about": about, "secret": True, "must": must, "choices": [], "default": "", "get": get}


def _program(kind: str, package: str, version: str, args=(), env=None) -> dict:
    return {"kind": kind, "package": package, "version": version, "args": list(args), "env": env or {}}


VETTED = [
    {"id": "wikipedia", "default": True, "title": "Wikipedia", "about": "Look up articles, their sections and short summaries.", "by": "Rudra Naik",
     "site": "https://github.com/rudra-ravi/wikipedia-mcp", "run": _program("pypi", "wikipedia-mcp", "2.0.1") | {
         "with": ["wikipedia-api==0.10.1"]}, "needs": [],  # later ones pass the proxy by, and find no article
     "use": ["search_wikipedia", "get_summary", "get_article"], "ask": "What does Wikipedia say about sea otters?"},
    {"id": "weather", "default": True, "title": "Weather", "about": "Forecasts and air quality for any place, from Open-Meteo.", "by": "cmer81",
     "site": "https://github.com/cmer81/open-meteo-mcp", "run": _program("npm", "open-meteo-mcp-server", "2.5.8"), "needs": [],
     "use": ["geocoding", "weather_forecast", "air_quality"], "ask": "Will it rain in Denver tomorrow?"},
    {"id": "page-reader", "default": True, "title": "Page reader", "about": "Read a web page as plain text. Quicker than opening it in the browser.",
     "by": "Model Context Protocol",
     "site": "https://github.com/modelcontextprotocol/servers", "run": _program("pypi", "mcp-server-fetch", "2026.12.25"), "needs": [],
     "use": ["fetch"], "ask": "Read this page and tell me the main points: "},
    {"id": "time-zones", "default": True, "title": "Time zones", "about": "The time anywhere, and a time in one place told in another.",
     "by": "Model Context Protocol",
     "site": "https://github.com/modelcontextprotocol/servers", "run": _program("pypi", "mcp-server-time", "2026.12.25"), "needs": [],
     "use": ["get_current_time", "convert_time"], "ask": "What time is it in Tokyo?"},
    {"id": "arxiv", "title": "arXiv papers", "about": "Find research papers and read their abstracts.", "by": "Joe Blazick",
     "site": "https://github.com/blazickjp/arxiv-mcp-server", "run": _program("pypi", "arxiv-mcp-server", "0.8.3"), "needs": [],
     "use": ["search_papers", "get_abstract"], "ask": "Find three recent papers about radio anomaly detection."},
    {"id": "microsoft-learn", "title": "Microsoft Learn", "about": "Microsoft's own documentation: Windows, SQL Server, Azure, Power BI.",
     "by": "Microsoft",
     "site": "https://learn.microsoft.com/training/support/mcp", "run": {"kind": "remote", "url": "https://learn.microsoft.com/api/mcp", "headers": {}},
     "needs": [], "use": ["microsoft_docs_search", "microsoft_docs_fetch", "microsoft_code_sample_search"],
     "ask": "How do I create an index in SQL Server?"},
    {"id": "aws-docs", "title": "AWS documentation", "about": "Amazon's own documentation for its cloud.", "by": "Amazon Web Services",
     "site": "https://github.com/awslabs/mcp", "run": {"kind": "remote", "url": "https://knowledge-mcp.global.api.aws", "headers": {}},
     "needs": [], "use": ["aws___search_documentation", "aws___read_documentation"], "ask": "How long can an S3 object lock last?"},
    {"id": "context7", "title": "Context7", "about": "Current documentation of programming libraries.", "by": "Upstash", "site": "https://context7.com",
     "run": {"kind": "remote", "url": "https://mcp.context7.com/mcp", "headers": {"CONTEXT7_API_KEY": "{CONTEXT7_API_KEY}"}},
     "needs": [_need("CONTEXT7_API_KEY", "Works without one. A free key allows more questions.", "https://context7.com/dashboard", must=False)],
     "use": ["resolve-library-id", "query-docs"], "ask": "How do I add a chart with python-pptx? Look at its documentation."},
    {"id": "deepwiki", "title": "DeepWiki", "about": "Ask about any public project on GitHub.", "by": "Cognition", "site": "https://deepwiki.com",
     "run": {"kind": "remote", "url": "https://mcp.deepwiki.com/mcp", "headers": {}}, "needs": [],
     "use": ["ask_wiki_question", "read_wiki_structure"], "ask": "How does the GitHub project ollama/ollama load a model?"},
    {"id": "github", "title": "GitHub", "about": "Your repositories, issues and pull requests.", "by": "GitHub",
     "site": "https://github.com/github/github-mcp-server",
     "run": {"kind": "remote", "url": "https://api.githubcopilot.com/mcp/", "headers": {"Authorization": "Bearer {GITHUB_TOKEN}"}},
     "needs": [_need("GITHUB_TOKEN", "A personal access token. Give it only the repositories and rights KOMET needs.",
                     "https://github.com/settings/personal-access-tokens")],
     "use": ["search_repositories", "get_file_contents", "list_issues", "list_pull_requests", "list_commits"], "key": True,
     "ask": "Which issues are open in my repository?"},
    {"id": "notion", "title": "Notion", "about": "Find and read your Notion pages.", "by": "Notion",
     "site": "https://github.com/makenotion/notion-mcp-server",
     "run": _program("npm", "@notionhq/notion-mcp-server", "2.7.0", env={"NOTION_TOKEN": "{NOTION_TOKEN}"}),
     "needs": [_need("NOTION_TOKEN", "The secret of a Notion integration of yours. It sees only the pages you share with it.",
                     "https://www.notion.so/profile/integrations")],
     "use": ["API-post-search", "API-retrieve-a-page", "API-retrieve-page-markdown", "API-get-block-children"], "key": True,
     "ask": "Find my Notion page about "},
    {"id": "linear", "title": "Linear", "about": "Your team's issues and projects.", "by": "Linear", "site": "https://linear.app/docs/mcp",
     "run": {"kind": "remote", "url": "https://mcp.linear.app/mcp/readonly", "headers": {"Authorization": "Bearer {LINEAR_API_KEY}"}},
     "needs": [_need("LINEAR_API_KEY", "A personal API key from Linear's settings. KOMET can only read with this tool.",
                     "https://linear.app/settings/account/security")],
     "use": [], "key": True, "ask": "What is assigned to me in Linear?"},
    {"id": "brave-search", "title": "Brave Search", "about": "A second web search beside KOMET's own.", "by": "Brave",
     "site": "https://github.com/brave/brave-search-mcp-server",
     "run": _program("npm", "@brave/brave-search-mcp-server", "2.2.0", env={"BRAVE_API_KEY": "{BRAVE_API_KEY}"}),
     "needs": [_need("BRAVE_API_KEY", "A key for the Brave Search API.", "https://api-dashboard.search.brave.com")],
     "use": ["brave_web_search"], "key": True, "ask": "Search with Brave for "},
]
