"""Entry point so the worker runs with ``python -m app.worker``."""

import asyncio

from app.worker import main

if __name__ == "__main__":
    asyncio.run(main())
