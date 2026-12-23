"""Start the API with `python -m app`, on the host and port chosen in config.py."""

import uvicorn

from . import config

if __name__ == "__main__":
    # Outside Docker: 127.0.0.1 = reachable from this computer only. Inside
    # Docker: 0.0.0.0 in the container, published on 127.0.0.1 by Compose.
    uvicorn.run("app.main:app", host=config.BACKEND_HOST, port=config.BACKEND_LISTEN_PORT)
