# Travel Agency — MAF + Microsoft Foundry Demo

A multi-agent travel-agency app built with **Microsoft Agent Framework (MAF)** and **Microsoft Foundry**. Three specialist agents (triage, flights, hotels) collaborate via the **Handoff** orchestration pattern to serve customers through a Flask web UI with SSE streaming.

```mermaid
graph LR
  User([User]) --> T[Triage Agent]
  T -- handoff --> F[Flight Agent]
  T -- handoff --> H[Hotel Agent]
  F -- handoff --> T
  H -- handoff --> T
  style T fill:#4B8BBE,color:#fff
  style F fill:#306998,color:#fff
  style H fill:#306998,color:#fff
```


## Prerequisites

- **Python 3.11+**
- **Azure CLI** — logged in (`az login`)
- **Microsoft Foundry project** with:
  - A deployed **gpt-4o** (or other chat model)
  - **Application Insights** linked (for tracing — optional but recommended)
- Packages listed below (install via pip)

## Quick start

### 1. Clone & install dependencies

```bash
git clone https://github.com/Valentina-Alto/microsoft-agent-framework-hosting-paths.git && cd microsoft-agent-framework-hosting-paths
pip install agent-framework[azure] azure-ai-projects azure-identity azure-monitor-opentelemetry flask python-dotenv
```

### 2. Configure environment

Create a `.env` file in the project root:

```env
# Microsoft Foundry project endpoint (Portal → Project settings)
FOUNDRY_PROJECT_ENDPOINT=https://<your-resource>.services.ai.azure.com/api/projects/<your-project>

# Model deployment name
FOUNDRY_MODEL=gpt-4o
```

### 3. Register agents in Foundry

```bash
python create_agents.py
```

This creates three Prompt Agent definitions in your Foundry project. You can test them immediately in the **Foundry playground**.

### 4. Run the app locally

```bash
python travel_app_v2.py
```

Open **http://localhost:5001** — ask about flights or hotels. The app calls the Foundry-hosted model through `FoundryChatClient` with `agent_reference` linking each call to the registered Prompt Agent for tracing.

## How it works

1. **`create_agents.py`** registers `triage-agent`, `flight-agent`, and `hotel-agent` as `PromptAgentDefinition`s in Foundry with their instructions and `FunctionTool` schemas.
2. **`travel_app_v2.py`** builds a local `HandoffBuilder` workflow that calls the Foundry-hosted model through `FoundryChatClient`, with `agent_reference` linking each call to the registered agent for tracing.
3. **Tracing** flows automatically: Azure Monitor + `AIProjectInstrumentor` + MAF's `enable_instrumentation` produce OTel spans that appear in the Foundry portal's Tracing tab.

## Hosting path implemented

This repo implements **Path A — Prompt Agent**: agents are registered declaratively in Foundry via `create_agents.py` and called through the Foundry-hosted model. The local Flask app (`travel_app_v2.py`) acts as a thin client that orchestrates the Prompt Agents using MAF's `HandoffBuilder`.

## Future development

- **Path B — Hosted Agent**: Package the travel-agency workflow as a Docker image (`linux/amd64`), push to Azure Container Registry, and register a `HostedAgentDefinition` in Foundry. This gives you full code control (custom orchestration, private libs) while Foundry manages hosting, identity, scaling, and observability. See the [Hosted Agents DevBlog](https://devblogs.microsoft.com/foundry/hosted-agents/) and [quickstart](https://learn.microsoft.com/en-us/azure/ai-foundry/quickstarts/create-hosted-agent) for details.
- **Path C — Self-Hosted**: Deploy the Flask app to App Service, ACA, AKS, or any compute — same code, no Foundry runtime dependency. You own scaling, secrets, and CI/CD.

## References

- [Microsoft Agent Framework docs](https://learn.microsoft.com/en-us/agent-framework/)
- [Microsoft Foundry overview](https://learn.microsoft.com/en-us/azure/ai-foundry/foundry-overview)
- [Prompt Agent quickstart](https://learn.microsoft.com/en-us/azure/ai-foundry/quickstarts/create-prompt-agent)
- [Hosted Agents (DevBlog)](https://devblogs.microsoft.com/foundry/hosted-agents/)
