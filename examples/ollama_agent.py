"""Record a real local model, then replay the run without it.

Needs `pip install openai`, a running Ollama and a model:
uv run python examples/ollama_agent.py qwen3:8b"""

import sys

from openai import OpenAI

import faultline as fl
from faultline.integrations.openai import wrap_openai
from faultline.sdk.runner import run_agent

client = wrap_openai(OpenAI(base_url="http://127.0.0.1:11434/v1", api_key="unused"), provider="ollama")


def agent(question: str, config: dict) -> str:
    reply = client.chat.completions.create(
        model=config["model"], messages=[{"role": "user", "content": question}], temperature=0
    )
    return reply.choices[0].message.content


if __name__ == "__main__":
    model = sys.argv[1] if len(sys.argv) > 1 else "qwen3:8b"
    run = run_agent(agent, "Name one prime number between 10 and 20.", {"model": model})
    print("live:    ", run.output or run.error)
    again = fl.replay(run.bundle, agent, mode="fixture")
    print("replayed:", again.bundle.trace.output, f"({again.run.status}, Ollama not contacted)")
