"""同一个键共享一把锁；持有者和等待者都离开后自动回收。"""

import asyncio
from weakref import WeakValueDictionary


class KeyedLocks[K](WeakValueDictionary[K, asyncio.Lock]):
    def __getitem__(self, key: K) -> asyncio.Lock:
        lock = self.get(key)
        if lock is None:
            lock = self[key] = asyncio.Lock()
        return lock
