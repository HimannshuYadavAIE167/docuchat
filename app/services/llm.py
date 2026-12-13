from typing import AsyncGenerator
from openai import AsyncOpenAI, OpenAI
from anthropic import AsyncAnthropic
from app.core.config import settings

_async_openai = AsyncOpenAI(
    api_key=settings.OPENAI_API_KEY,
    base_url=settings.OPENAI_BASE_URL or None,
)
_sync_openai = OpenAI(
    api_key=settings.OPENAI_API_KEY,
    base_url=settings.OPENAI_BASE_URL or None,
)
_async_anthropic = AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)


def complete_fast_sync(system_prompt: str, user_prompt: str) -> str:
    resp = _sync_openai.chat.completions.create(
        model=settings.FAST_LLM_MODEL,
        temperature=0.0,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    )
    return (resp.choices[0].message.content or "").strip()


async def complete_fast_async(system_prompt: str, user_prompt: str) -> str:
    resp = await _async_openai.chat.completions.create(
        model=settings.FAST_LLM_MODEL,
        temperature=0.0,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    )
    return (resp.choices[0].message.content or "").strip()


async def stream_answer(
    system_prompt: str,
    messages: list[dict[str, str]],
) -> AsyncGenerator[dict, None]:
    if settings.LLM_PROVIDER == "anthropic":
        async with _async_anthropic.messages.stream(
            model="claude-3-5-sonnet-latest",
            max_tokens=1500,
            temperature=0.1,
            system=system_prompt,
            messages=messages,
        ) as stream:
            async for text in stream.text_stream:
                yield {"type": "token", "text": text}
            final = await stream.get_final_message()
            yield {
                "type": "usage",
                "input_tokens": final.usage.input_tokens,
                "output_tokens": final.usage.output_tokens,
            }
    else:
        stream = await _async_openai.chat.completions.create(
            model=settings.STRONG_LLM_MODEL,
            temperature=0.1,
            stream=True,
            stream_options={"include_usage": True},
            messages=[{"role": "system", "content": system_prompt}, *messages],
        )
        async for chunk in stream:
            if chunk.choices and chunk.choices[0].delta.content:
                yield {"type": "token", "text": chunk.choices[0].delta.content}
            if getattr(chunk, "usage", None):
                yield {
                    "type": "usage",
                    "input_tokens": chunk.usage.prompt_tokens,
                    "output_tokens": chunk.usage.completion_tokens,
                }