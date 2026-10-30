"""Running the HTTP application: one process, one worker, no reload.

One worker is the tested topology on SQLite. More workers would also split the in-memory abuse
limits; they are not offered here. Uvicorn's own request logging is off so a URL never reaches a
log by accident (the application logs route templates), and it announces no server header.
"""

import uvicorn

from app.runtime.config import RuntimeConfig
from app.web.app import create_app

KEEP_ALIVE_SECONDS = 5
MAX_CONCURRENT_CONNECTIONS = 64


def serve(config: RuntimeConfig) -> None:
    uvicorn.run(create_app(config), host=config.web.host, port=config.web.port, workers=1, reload=False, proxy_headers=False,
                server_header=False, date_header=False, access_log=False, log_config=None,
                timeout_keep_alive=KEEP_ALIVE_SECONDS, limit_concurrency=MAX_CONCURRENT_CONNECTIONS)
