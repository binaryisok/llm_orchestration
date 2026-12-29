"""Single-process production entry point."""

import os
import signal
import socket
from types import FrameType

import uvicorn

from app.main import app
from app.socket_handler import FRAME_BYTES


class Server(uvicorn.Server):
    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        if not self.should_exit:
            signal.alarm(9)
            app.state.drain.stopping = True
        self.should_exit = True

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        for server in self.servers:
            server.close()
        await app.state.drain.close_sockets()
        await super().shutdown(sockets)


def run() -> None:
    signal.signal(signal.SIGALRM, lambda *_: os._exit(1))
    Server(
        uvicorn.Config(
            app,
            host="0.0.0.0",
            port=int(os.getenv("PORT", "8000")),
            ws_max_size=FRAME_BYTES,
            timeout_graceful_shutdown=4,
        )
    ).run()


if __name__ == "__main__":
    run()
