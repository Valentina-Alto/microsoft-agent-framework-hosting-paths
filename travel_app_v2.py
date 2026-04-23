"""
travel_app_v2.py
─────────────
Flask app that orchestrates the 3 travel-agency agents using
Microsoft Agent Framework Handoff Workflow, served via SSE.

Changes from travel_app.py:
  1. Persistent event loop  — fixes "is bound to a different event loop"
  2. Trace-context propagation disabled — fixes missing traces for
     flight/hotel agents (agent_reference body param is sufficient)
  3. Diagnostic span logging to console

Register agents in Foundry first:  python create_agents.py
Then run the app:                  python travel_app_v2.py
"""

import os

# ── Load .env FIRST — before any other imports ───────────────────────
try:
    from dotenv import load_dotenv
    load_dotenv(override=True)
except ImportError:
    pass

# ── GenAI tracing env vars — MUST be set before SDK imports ──────────
os.environ["AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING"] = "true"
os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "true"
# MAF-specific env vars (read by agent_framework internals)
os.environ["ENABLE_SENSITIVE_DATA"] = "true"

import json
import asyncio
import uuid
import atexit
from typing import Any, Mapping, Sequence
from queue import Queue, Empty
from threading import Thread

from flask import Flask, render_template, request, Response, jsonify

from agent_framework import WorkflowEvent
from agent_framework._types import Message
from agent_framework.foundry import FoundryChatClient
from agent_framework.orchestrations import HandoffBuilder, HandoffAgentUserRequest
from agent_framework.observability import create_resource, enable_instrumentation
from azure.identity import AzureCliCredential
from azure.ai.projects import AIProjectClient
from azure.ai.projects.telemetry import AIProjectInstrumentor
from azure.monitor.opentelemetry import configure_azure_monitor
from opentelemetry import trace

from create_agents import AGENT_DEFS


# ── TracingFoundryChatClient ───────────────────────────────────────────

class TracingFoundryChatClient(FoundryChatClient):
    """FoundryChatClient that injects agent_reference for Foundry tracing.

    Always sends agent_reference and strips local tools from the API request.
    Foundry serves tools from the registered agent definition.  Local tool
    execution still works because the agent’s internal registry is unchanged.
    """

    def __init__(self, *, agent_ref_name: str | None = None, **kwargs: Any):
        super().__init__(**kwargs)
        self._agent_ref_name = agent_ref_name

    async def _prepare_options(
        self,
        messages: Sequence[Message],
        options: Mapping[str, Any],
    ) -> dict[str, Any]:
        run_options = await super()._prepare_options(messages, options)
        if self._agent_ref_name:
            run_options["extra_body"] = {
                "agent_reference": {
                    "id": self._agent_ref_name,
                    "name": self._agent_ref_name,
                    "type": "agent_reference",
                }
            }
            run_options.pop("tools", None)
            run_options.pop("parallel_tool_calls", None)
        return run_options

# ── Foundry Tracing Setup ──────────────────────────────────────────────


def _patch_responses_instrumentor():
    """Work around an SDK bug where _append_to_message_attribute assumes
    span.span_instance always has an 'attributes' property.  NonRecordingSpan
    (used when tracing context is lost during handoffs) does not.
    """
    try:
        import azure.ai.projects.telemetry._responses_instrumentor as _ri
        for name in dir(_ri):
            cls = getattr(_ri, name, None)
            if isinstance(cls, type) and hasattr(cls, "_append_to_message_attribute"):
                _orig = cls._append_to_message_attribute

                def _safe_append(self, span, attribute_name, new_messages, _orig=_orig):
                    si = getattr(span, "span_instance", None)
                    if si is not None and not hasattr(si, "attributes"):
                        print(f"   [patch] Skipped _append_to_message_attribute — NonRecordingSpan "
                              f"(attr={attribute_name})")
                        return
                    return _orig(self, span, attribute_name, new_messages)

                cls._append_to_message_attribute = _safe_append
                print("   [patch] _append_to_message_attribute guarded for NonRecordingSpan")
                break
    except Exception as exc:
        print(f"   [patch] Could not apply NonRecordingSpan workaround: {exc}")


def _add_diagnostic_span_processor():
    """Add a simple span processor that logs span start/end to console."""
    try:
        from opentelemetry.sdk.trace import SpanProcessor
        from opentelemetry.sdk.trace import TracerProvider as SdkTracerProvider

        class _DiagProcessor(SpanProcessor):
            def on_start(self, span, parent_context=None):
                pid = ""
                if span.parent and hasattr(span.parent, "span_id"):
                    pid = f" parent={span.parent.span_id:#018x}"
                print(f"   [SPAN+] {span.name}  trace={span.context.trace_id:#034x}{pid}")

            def on_end(self, span):
                st = span.status.status_code.name if span.status else "?"
                print(f"   [SPAN-] {span.name}  status={st}")

            def shutdown(self):
                pass

            def force_flush(self, timeout_millis=0):
                return True

        provider = trace.get_tracer_provider()
        # The real provider may be wrapped; try to get the underlying SDK provider
        real = getattr(provider, "_real_provider", provider)
        if isinstance(real, SdkTracerProvider):
            real.add_span_processor(_DiagProcessor())
            print("   [diag] Diagnostic span processor added")
        else:
            print(f"   [diag] Provider type {type(real).__name__} — skipping diagnostic processor")
    except Exception as exc:
        print(f"   [diag] Could not add diagnostic span processor: {exc}")


def _setup_tracing():
    """Connect OpenTelemetry to the Foundry-linked Application Insights."""
    endpoint = os.environ.get("FOUNDRY_PROJECT_ENDPOINT")
    if not endpoint:
        print("[WARN] FOUNDRY_PROJECT_ENDPOINT not set - tracing disabled")
        return

    try:
        project = AIProjectClient(
            endpoint=endpoint,
            credential=AzureCliCredential(),
        )
        conn_str = project.telemetry.get_application_insights_connection_string()
        project.close()

        if not conn_str:
            print("[WARN] No Application Insights linked to Foundry project - tracing disabled")
            return

        print(f"   App Insights connection: {conn_str[:60]}...")

        # Step 1: Azure Monitor with MAF resource
        configure_azure_monitor(
            connection_string=conn_str,
            resource=create_resource(),
            enable_live_metrics=True,
        )
        print("   [1/4] Azure Monitor configured with MAF resource")

        # Step 2: Activate agent_framework telemetry code paths
        enable_instrumentation(enable_sensitive_data=True)
        print("   [2/4] agent_framework instrumentation enabled")

        # Step 3: AIProjectInstrumentor — DISABLE trace context propagation.
        # With enable_trace_context_propagation=True the SDK injects traceparent
        # headers and may clobber the local OTel context from server responses,
        # causing subsequent agents to get NonRecordingSpan.  The agent_reference
        # in the request body already provides the Foundry linkage we need.
        AIProjectInstrumentor().instrument(
            enable_content_recording=True,
            enable_trace_context_propagation=False,   # ← KEY FIX
        )
        print("   [3/4] AIProjectInstrumentor enabled (trace-ctx-propagation OFF)")

        # Step 4: Patch SDK bug with NonRecordingSpan during handoffs
        _patch_responses_instrumentor()

        # Diagnostic processor (helps verify spans for all agents)
        _add_diagnostic_span_processor()

        # Flush spans on process exit
        def _flush_on_exit():
            provider = trace.get_tracer_provider()
            if hasattr(provider, "force_flush"):
                provider.force_flush(timeout_millis=5000)
        atexit.register(_flush_on_exit)

        print("[OK] Tracing enabled - spans will appear in Foundry portal")
    except Exception as exc:
        import traceback
        print(f"[WARN] Could not set up tracing: {exc}")
        traceback.print_exc()
        print("   The app will still work, just without traces in Foundry.")


# ── Initialisation guard (reloader-safe) ──────────────────────────────

_reloader_active = os.environ.get("WERKZEUG_RUN_MAIN") is not None
_is_reloader_child = os.environ.get("WERKZEUG_RUN_MAIN") == "true"

if not _reloader_active or _is_reloader_child:
    _setup_tracing()

tracer = trace.get_tracer(__name__)

app = Flask(__name__)


# ── Persistent event loop ─────────────────────────────────────────────
# A single background thread owns the asyncio loop.  All workflow work
# is scheduled here so that async objects (workflow state, Futures, etc.)
# are never moved across event loops.

_loop = asyncio.new_event_loop()


def _start_event_loop():
    asyncio.set_event_loop(_loop)
    _loop.run_forever()


_loop_thread = Thread(target=_start_event_loop, daemon=True, name="async-loop")
_loop_thread.start()


# Active workflow sessions (always accessed from _loop thread)
_sessions: dict = {}


# ── Workflow Factory ───────────────────────────────────────────────────


def _create_workflow():
    """Build a fresh Handoff workflow with 3 travel-agency agents."""
    endpoint = os.environ["FOUNDRY_PROJECT_ENDPOINT"]
    model = os.environ.get("FOUNDRY_MODEL", "gpt-4o")
    credential = AzureCliCredential()

    agents = {}
    for agent_name, defn in AGENT_DEFS.items():
        client = TracingFoundryChatClient(
            project_endpoint=endpoint,
            model=model,
            credential=credential,
            agent_ref_name=agent_name,
        )
        kwargs = dict(
            name=defn["local_name"],
            id=agent_name,
            instructions=defn["instructions"],
            description=defn["description"],
            require_per_service_call_history_persistence=True,
        )
        if defn["tools"]:
            kwargs["tools"] = defn["tools"]
        agents[defn["local_name"]] = client.as_agent(**kwargs)

    triage = agents["triage_agent"]
    flights = agents["flight_agent"]
    hotels = agents["hotel_agent"]

    return (
        HandoffBuilder(
            name="travel_agency",
            participants=[triage, flights, hotels],
        )
        .add_handoff(triage, [flights, hotels])   # triage → specialists
        .add_handoff(flights, [triage])            # flight → triage only
        .add_handoff(hotels, [triage])             # hotel  → triage only
        .with_start_agent(triage)
        .with_autonomous_mode(
            turn_limits={
                "triage_agent": 2,
                "flight_agent": 3,
                "hotel_agent": 3,
            }
        )
        .build()
    )


# ── Async Workflow Runner ──────────────────────────────────────────────


async def _run(session_id: str, message: str, q: Queue):
    """Execute one turn of the handoff workflow and push SSE events into *q*."""
    if session_id not in _sessions:
        _sessions[session_id] = {"workflow": _create_workflow(), "pending": []}
        q.put({"type": "info", "text": "Travel Agency agents initialized — processing your request..."})

    sess = _sessions[session_id]
    workflow = sess["workflow"]
    pending = sess["pending"]

    # Track agent that is actually producing user-visible output, NOT the
    # raw executor_invoked stream.  HandoffBuilder uses fan-out edges to
    # broadcast conversation history, so every agent gets executor_invoked
    # repeatedly even when it does no work.  Real handoffs are signalled by
    # the `handoff_sent` event (emitted only when a handoff tool is called).
    last_speaking_agent: list[str | None] = [None]
    initial_active_sent: list[bool] = [False]

    def _handle(event: WorkflowEvent):
        if event.type == "executor_invoked":
            # Only use this to mark the very first active agent (the start
            # agent of the workflow).  Subsequent agent activity is driven
            # by `handoff_sent` and `output` events.
            if not initial_active_sent[0]:
                initial_active_sent[0] = True
                q.put({"type": "agent_active", "agent": event.executor_id})
                last_speaking_agent[0] = event.executor_id

        elif event.type == "handoff_sent":
            # A real handoff: the source agent invoked a handoff_to_* tool.
            data = event.data
            source = getattr(data, "source", None)
            target = getattr(data, "target", None)
            if source and target:
                q.put({"type": "handoff", "from_agent": source, "to_agent": target})
                last_speaking_agent[0] = target

        elif event.type == "output":
            data = getattr(event, "data", None)
            if data is not None:
                text = getattr(data, "text", None) or ""
                agent = getattr(data, "author_name", None) or event.executor_id or last_speaking_agent[0] or ""
                if text.strip():
                    last_speaking_agent[0] = agent
                    q.put({"type": "agent_message", "agent": agent, "text": text})

        elif event.type == "request_info" and isinstance(event.data, HandoffAgentUserRequest):
            sess["pending"].append(event)
            agent = event.executor_id or last_speaking_agent[0]
            q.put({"type": "waiting_for_input", "agent": agent})

    with tracer.start_as_current_span(
        "travel_agent_turn",
        attributes={"session.id": session_id, "user.message_length": len(message)},
    ):
        if pending:
            responses = {
                r.request_id: HandoffAgentUserRequest.create_response(message)
                for r in pending
            }
            sess["pending"] = []
            async for ev in workflow.run(responses=responses, stream=True):
                _handle(ev)
            q.put({"type": "workflow_complete"})
        else:
            try:
                async for ev in workflow.run(message, stream=True):
                    _handle(ev)
                q.put({"type": "workflow_complete"})
            except Exception as exc:
                import traceback
                traceback.print_exc()
                q.put({"type": "error", "text": str(exc)})
                return

    # Flush traces so they appear in Foundry without waiting for the
    # BatchSpanProcessor's 5-second schedule.
    provider = trace.get_tracer_provider()
    if hasattr(provider, "force_flush"):
        provider.force_flush(timeout_millis=3000)


async def _run_safe(session_id: str, message: str, q: Queue):
    """Wrapper that guarantees None sentinel is pushed to *q*."""
    try:
        await _run(session_id, message, q)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        q.put({"type": "error", "text": str(exc)})
    finally:
        q.put(None)


# ── Flask Routes ───────────────────────────────────────────────────────


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/chat", methods=["POST"])
def chat():
    data = request.get_json(force=True)
    message = (data.get("message") or "").strip()
    session_id = data.get("session_id") or str(uuid.uuid4())

    if not message:
        return jsonify(error="empty message"), 400

    q: Queue = Queue()

    # Schedule the coroutine on the persistent event loop — no new loop
    # or thread per request.  This avoids "is bound to a different event
    # loop" because the workflow is always accessed from _loop.
    asyncio.run_coroutine_threadsafe(_run_safe(session_id, message, q), _loop)

    def generate():
        yield f"data: {json.dumps({'type': 'session', 'session_id': session_id})}\n\n"
        while True:
            try:
                ev = q.get(timeout=180)
            except Empty:
                yield f"data: {json.dumps({'type': 'error', 'text': 'Timeout waiting for agent response'})}\n\n"
                break
            if ev is None:
                break
            yield f"data: {json.dumps(ev)}\n\n"

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ── Entry Point ────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("\n  Travel Agency v2 running at http://localhost:5001\n")
    app.run(debug=True, port=5001, threaded=True, use_reloader=False)
