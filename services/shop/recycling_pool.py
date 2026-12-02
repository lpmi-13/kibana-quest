"""A small database pool with a maximum connection lifetime.

Requests use the connections in turn. A connection past its lifetime is replaced
on its next use, and if that replacement fails, that one request fails. Failures
therefore spread gradually when something changes for new connections only, while
older connections keep working until they expire.
"""

import asyncio
import contextlib
import itertools
import random
import time
from dataclasses import dataclass, field

import psycopg


@dataclass
class _Slot:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    conn: object | None = None
    expires_at: float = 0.0


class RecyclingPool:
    def __init__(
        self,
        conninfo,
        size=6,
        lifetime_min=60.0,
        lifetime_max=90.0,
        connect=None,
        clock=time.monotonic,
        rng=random,
    ):
        self._conninfo = conninfo
        self._slots = [_Slot() for _ in range(size)]
        self._turn = itertools.count()
        self._lifetime = (lifetime_min, lifetime_max)
        self._connect = connect or self._default_connect
        self._clock = clock
        self._rng = rng

    async def _default_connect(self):
        return await psycopg.AsyncConnection.connect(self._conninfo, autocommit=True)

    @property
    def open_connections(self):
        return sum(1 for slot in self._slots if slot.conn is not None)

    async def _discard(self, slot):
        conn, slot.conn = slot.conn, None
        if conn is not None:
            with contextlib.suppress(Exception):
                await conn.close()

    async def _ready(self, slot):
        usable = (
            slot.conn is not None
            and not slot.conn.closed
            and self._clock() < slot.expires_at
        )
        if usable:
            return slot.conn
        await self._discard(slot)
        slot.conn = await self._connect()
        slot.expires_at = self._clock() + self._rng.uniform(*self._lifetime)
        return slot.conn

    @contextlib.asynccontextmanager
    async def connection(self):
        slot = self._slots[next(self._turn) % len(self._slots)]
        async with slot.lock:
            conn = await self._ready(slot)
            try:
                yield conn
            except psycopg.OperationalError:
                await self._discard(slot)
                raise

    async def close(self):
        for slot in self._slots:
            await self._discard(slot)
