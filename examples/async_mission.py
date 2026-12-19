"""Pasos independientes de una misión en paralelo con acall (presupuesto y trazas compartidos)."""
import asyncio, vigia
from vigia import Guard, Budget

guard = Guard(namespace="tomi-personal", budgets=[Budget("ns:tomi-personal", max_usd=0.5)])

async def resumir(model, texto):
    ...  # await cliente.chat(model=model, ...) -> respuesta con .usage

async def main(textos):
    with vigia.span("mision:resumenes", "mission", namespace="tomi-personal", mission_id="m-7"):
        return await asyncio.gather(*[
            guard.acall(lambda m, t=t: resumir(m, t), agent="summarizer", action="resumir",
                        models=["gpt-4o", "gpt-4o-mini", "ollama/qwen2.5:7b"], mission_id="m-7",
                        args=t[:50], timeout=30) for t in textos])
