"""Agent registry. Every system plugs into the same engine (harness/) through harness.agent.Agent."""


def get_agent(name: str, model=None):
    if name == "oracle":
        from .test_agents import OracleAgent
        return OracleAgent()
    if name == "null":
        from .test_agents import NullAgent
        return NullAgent()
    if name == "leaky":
        from .test_agents import LeakyAgent
        return LeakyAgent()
    if name in ("model_a", "model_a_noplan", "model_a_noretrieval", "model_a_nocode"):
        from model_a.agent import ModelA
        return ModelA(model=model or "qwen3.5:9b", use_planner=name != "model_a_noplan",
                      use_retrieval=name != "model_a_noretrieval", use_code=name != "model_a_nocode")
    if name == "openjarvis":
        from baseline_reproduction.agent import OpenJarvisAgent
        return OpenJarvisAgent(model=model or "qwen3.5:9b")
    raise ValueError(f"unknown agent {name!r}")
