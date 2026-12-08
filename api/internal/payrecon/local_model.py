"""Keep payment investigations on a configured loopback model instance."""

import os


def endpoint():
    port=int(os.getenv("PAYRECON_LOCAL_MODEL_PORT","8091"))
    if not 1<=port<=65535:
        raise ValueError("Invalid loopback model port")
    return f"http://127.0.0.1:{port}/v1"
