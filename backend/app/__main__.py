"""Start the API with `python -m app`, on the port chosen in .env."""

import uvicorn

from . import config

if __name__ == "__main__":
    # 127.0.0.1 = reachable from this computer only.
    uvicorn.run("app.main:app", host="127.0.0.1", port=config.BACKEND_PORT)
