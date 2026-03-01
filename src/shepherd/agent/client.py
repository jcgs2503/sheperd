import logging
from dataclasses import dataclass, field
from typing import Any, AsyncGenerator

import anthropic

log = logging.getLogger(__name__)


@dataclass
class ToolCall:
    """A tool call from the PTC sandbox."""

    id: str
    name: str
    input: dict[str, Any]
    _result: dict[str, Any] | None = field(default=None, repr=False)

    def send_result(self, result: dict[str, Any]) -> None:
        self._result = result


@dataclass
class FinalResponse:
    """The agent's final text response."""

    text: str


class AgentClient:
    """Anthropic API client configured for PTC."""

    def __init__(self, api_key: str, model: str) -> None:
        self._client = anthropic.AsyncAnthropic(api_key=api_key)
        self._model = model

    async def run_trigger(
        self,
        system: str,
        user_message: str,
        tools: list[dict],
    ) -> AsyncGenerator[ToolCall | FinalResponse, None]:
        """Send PTC request, yield tool calls. Caller handles each and calls send_result()."""
        messages: list[dict] = [{"role": "user", "content": user_message}]

        while True:
            response = await self._client.messages.create(
                model=self._model,
                max_tokens=4096,
                system=system,
                messages=messages,
                tools=tools,
                betas=["interleaved-thinking-2025-05-14"],
            )

            if response.stop_reason == "tool_use":
                # Extract tool calls from response
                tool_calls: list[ToolCall] = []
                for block in response.content:
                    if block.type == "tool_use":
                        tc = ToolCall(id=block.id, name=block.name, input=block.input)
                        tool_calls.append(tc)
                        yield tc

                # Build assistant message with full content
                assistant_content = []
                for block in response.content:
                    if block.type == "text":
                        assistant_content.append({"type": "text", "text": block.text})
                    elif block.type == "thinking":
                        assistant_content.append(
                            {
                                "type": "thinking",
                                "thinking": block.thinking,
                                "signature": block.signature,
                            }
                        )
                    elif block.type == "tool_use":
                        assistant_content.append(
                            {
                                "type": "tool_use",
                                "id": block.id,
                                "name": block.name,
                                "input": block.input,
                            }
                        )

                # Build tool results
                tool_results = []
                for tc in tool_calls:
                    result = tc._result or {"error": "no result provided"}
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": tc.id,
                            "content": str(result),
                        }
                    )

                messages.append({"role": "assistant", "content": assistant_content})
                messages.append({"role": "user", "content": tool_results})

            elif response.stop_reason == "end_turn":
                # Extract final text
                text_parts = []
                for block in response.content:
                    if block.type == "text":
                        text_parts.append(block.text)
                yield FinalResponse(text="\n".join(text_parts))
                return
            else:
                log.warning("Unexpected stop_reason: %s", response.stop_reason)
                yield FinalResponse(text="[Agent stopped unexpectedly]")
                return
