"""The interface every system implements (baseline, Model A, future models B/C/D).

The engine calls:
    agent.start(prompt, tools, context) -> final answer text
    agent.followup(message)             -> answer text   (only for tasks with a follow-up, e.g. "undo that")
Inside, the agent may call tools.call(name, args) as often as it likes.

`context` holds what a real assistant would know without searching:
    today ("2026-11-10T09:00"), weekday, user name, email, role, city, timezone.
Agents report LLM usage in self.usage so the engine can compute cost and token counts.
"""


class Agent:
    name = "agent"
    model = None

    def __init__(self):
        self.usage = {"llm_calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0}

    def reset_usage(self):
        self.usage = {"llm_calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0}

    def start(self, prompt: str, tools, context: dict) -> str:
        raise NotImplementedError

    def followup(self, message: str) -> str:
        raise NotImplementedError
