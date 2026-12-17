"""Forward disposable PostgreSQL connections to the test role's Unix socket."""

import asyncio
import sys


async def copy(source, destination):
    while chunk := await source.read(64 * 1024):
        destination.write(chunk)
        await destination.drain()
    if destination.can_write_eof():
        destination.write_eof()


async def bridge(reader, writer):
    postgres_writer = None
    try:
        postgres_reader, postgres_writer = await asyncio.open_unix_connection(
            sys.argv[1]
        )
        async with asyncio.TaskGroup() as streams:
            streams.create_task(copy(reader, postgres_writer))
            streams.create_task(copy(postgres_reader, writer))
    finally:
        writer.close()
        if postgres_writer is not None:
            postgres_writer.close()


async def main():
    async with await asyncio.start_server(bridge, "0.0.0.0", 15432) as server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
