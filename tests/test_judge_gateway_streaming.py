"""The judge's loopback gateway must be able to stream Anthropic messages calls, which LiteLLM only manages
when its fastapi dependency is installed.
"""

import pytest

pytest.importorskip("litellm")


def test_the_streamed_messages_iterator_imports():
    # Without fastapi this module fails to import: it reaches litellm.proxy, which needs it.
    import litellm.llms.anthropic.experimental_pass_through.messages.streaming_iterator  # noqa: F401


def test_a_streamed_gateway_call_does_not_raise_importerror():
    import litellm

    async def first_chunk():
        result = await litellm.anthropic.messages.acreate(
            model="anthropic/claude-haiku-4-5",
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=1,
            stream=True,
        )
        return result

    # The call itself may fail without a key or network; what must not happen is the streaming
    # iterator's ModuleNotFoundError surfacing as a 500 before any provider call.
    try:
        import asyncio

        asyncio.run(first_chunk())
    except ModuleNotFoundError as exc:
        pytest.fail(f"the streamed path's imports are broken: {exc}")
    except Exception:  # noqa: BLE001 - key and network errors are the test environment's own
        pass


def test_the_gateway_app_builds():
    from coworker_bench.grader import gateway

    gateway.make_app("token")
