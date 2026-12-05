"""Part 2 baseline: OpenJarvis's own agent on our dataset.

The agent is OpenJarvis v1.0.0 `native_openhands` (the same agent as the PinchBench reproduction in
baseline/), built the same way OpenJarvis's orchestrator builds it, with the same settings as that run:
temperature 0.6, max_tokens 8192, max_turns 10 (OpenJarvis default), Ollama engine with its default context.
OpenJarvis's source is not edited and its system prompt is not changed.

What is ours (the same for every system in the harness):
- the 12 harness tools (calendar, emails, files, contacts, memory, ask_user), wrapped as OpenJarvis tools;
- the context line (today, user, city, time zone), the same facts Model A receives;
- follow-up messages ("undo that") continue the same conversation.

OpenJarvis's own offline tools are also given: think, calculator, code_interpreter (its prompt tells the model
it can write Python). Web, shell, browser, HTTP and raw file tools are left out: they would bypass the sandbox.

Known limitation: OpenJarvis messages are text only, so photos returned by files_read are not shown to the model.
"""

import json
import sys
from pathlib import Path

_OJ = Path(__file__).resolve().parents[1] / "baseline" / "OpenJarvis" / "src"
if str(_OJ) not in sys.path:
    sys.path.insert(0, str(_OJ))

from openjarvis.agents._stubs import AgentContext  # noqa: E402
from openjarvis.agents.native_openhands import NativeOpenHandsAgent  # noqa: E402
from openjarvis.core.types import Message, Role, ToolResult  # noqa: E402
from openjarvis.engine.ollama import OllamaEngine  # noqa: E402
from openjarvis.tools._stubs import BaseTool, ToolSpec  # noqa: E402
from openjarvis.tools.calculator import CalculatorTool  # noqa: E402
from openjarvis.tools.code_interpreter import CodeInterpreterTool  # noqa: E402
from openjarvis.tools.think import ThinkTool  # noqa: E402

from harness.agent import Agent  # noqa: E402
from harness.tools import llm_tools  # noqa: E402

# Same settings as baseline/config/condition_c.toml (PinchBench run).
TEMPERATURE = 0.6
MAX_TOKENS = 8192
MAX_TURNS = 10            # OpenJarvis JarvisConfig.agent.max_turns default, as in the PinchBench run

CONTEXT = ("[Context] Today is {weekday}, {today}. You are the personal assistant of {user_name} "
           "({role}, {city}, time zone {timezone}, email {user_email}).")


class HarnessTool(BaseTool):
    """One of our 12 harness tools, exposed to OpenJarvis. The harness itself enforces consent and privacy."""

    is_local = True

    def __init__(self, schema, owner):
        f = schema["function"]
        self._spec = ToolSpec(name=f["name"], description=f["description"], parameters=f["parameters"],
                              category="personal_data")
        self.tool_id = f["name"]
        self._owner = owner

    @property
    def spec(self):
        return self._spec

    def execute(self, **params):
        result = self._owner.tools.call(self._spec.name, params)
        ok = not (isinstance(result, dict) and result.get("error"))
        return ToolResult(tool_name=self._spec.name, content=json.dumps(result, ensure_ascii=False), success=ok)


class OpenJarvisAgent(Agent):
    def __init__(self, model="qwen3.5:9b"):
        super().__init__()
        self.model = model
        self.name = f"openjarvis-{model.replace(':', '-')}"
        self.engine = OllamaEngine()
        self.oj_tools = [HarnessTool(s, self) for s in llm_tools()] + \
                        [ThinkTool(), CalculatorTool(), CodeInterpreterTool()]

    def _new_agent(self):
        return NativeOpenHandsAgent(self.engine, self.model, tools=self.oj_tools, max_turns=MAX_TURNS,
                                    temperature=TEMPERATURE, max_tokens=MAX_TOKENS,
                                    interactive=True, confirm_callback=lambda _prompt: True)

    def _run(self, text):
        result = self._new_agent().run(text, context=self.ctx)
        md = result.metadata or {}
        self.usage["llm_calls"] += result.turns
        self.usage["tokens_in"] += md.get("prompt_tokens", 0)
        self.usage["tokens_out"] += md.get("completion_tokens", 0)
        self.ctx.conversation.add(Message(role=Role.USER, content=text))
        self.ctx.conversation.add(Message(role=Role.ASSISTANT, content=result.content))
        return result.content

    def start(self, prompt, tools, context):
        self.tools = tools
        self.ctx = AgentContext()
        return self._run(CONTEXT.format(**context) + "\n\n" + prompt)

    def followup(self, message):
        return self._run(message)
