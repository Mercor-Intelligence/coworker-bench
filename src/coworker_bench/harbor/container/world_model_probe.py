"""Check that the world can call the coworker model before the gateway starts."""

import asyncio
import os
from contextlib import redirect_stderr, redirect_stdout

from coworker_bench.environment.utils.coworker_model import vca_effort, vca_model_override
from coworker_bench.provider_env import LITELLM_PROXY, provider_env, uses_gateway

PROBE_TIMEOUT_SEC = 10
RETRY_BACKOFF_SEC = 0.5


async def probe() -> str | None:
    if os.environ.get("CB_WORLD_GOLD", "").strip().lower() in {"1", "true", "yes"}:
        return None
    try:
        model = vca_model_override()
    except ValueError:
        return "[world] Invalid coworker route; check CB_MODEL_PROVIDER and CB_VCA_MODEL"
    if not model:
        return None

    import litellm

    from coworker_bench.agent.utils.llm import generate_response

    litellm.suppress_debug_info = True
    try:
        provider = litellm.get_llm_provider(model)[1]
        names = LITELLM_PROXY if uses_gateway(LITELLM_PROXY) else provider_env(model)
    except Exception:  # noqa: BLE001 - provider errors can include credentials
        return "[world] Unrecognized coworker provider; check CB_VCA_MODEL"
    for attempt in range(2):
        if attempt:
            await asyncio.sleep(RETRY_BACKOFF_SEC)
        try:
            effort = vca_effort()
            args = {"max_tokens": 64}
            if effort != "default":
                args["reasoning_effort"] = effort
            async with asyncio.timeout(PROBE_TIMEOUT_SEC):
                await generate_response.__wrapped__(
                    model=model,
                    messages=[{"role": "user", "content": "Reply with OK."}],
                    tools=[],
                    llm_response_timeout=PROBE_TIMEOUT_SEC,
                    extra_args=args,
                )
        except (litellm.AuthenticationError, litellm.PermissionDeniedError):
            reason = "authentication failed"
            break
        except (TimeoutError, litellm.Timeout):
            reason = "timed out"
        except Exception:  # noqa: BLE001 - never report raw provider errors
            reason = "request failed"
        else:
            return None
    variables = ", ".join(names) or "the provider configuration"
    return f"[world] Coworker model probe for {provider}: {reason}; check {variables} and CB_VCA_MODEL"


def main() -> int:
    with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
        problem = asyncio.run(probe())
    if not problem:
        return 0
    print(problem)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
