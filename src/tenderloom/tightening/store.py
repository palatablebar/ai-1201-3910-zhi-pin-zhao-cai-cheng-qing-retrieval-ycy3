"""收紧决定的带锁原子 JSON 存储（与发布目录同样的落盘纪律）。

文件结构::

    {"plans": {"<epoch>": <tightening plan dict>}}

每个激活代际最多保留一份当前收紧决定；重新判定会覆盖该代际的决定，
``release`` 解除该代际的收紧。状态目录被删除或进程重启后决定不丢失。
"""

import fcntl
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..model import encoded


class TighteningStore:
    def __init__(self, location):
        self.data = Path(location)
        self.data.parent.mkdir(exist_ok=True, parents=True)
        self.mutex = self.data.with_suffix('.lock')

    def _read(self):
        if not self.data.exists():
            return {'plans': {}}
        try:
            contents = json.loads(self.data.read_bytes())
        except (ValueError, OSError):
            return {'plans': {}}
        if not isinstance(contents, dict) or not isinstance(contents.get('plans'), dict):
            return {'plans': {}}
        return contents

    def _commit(self, body):
        temporary = None
        try:
            with NamedTemporaryFile(dir=self.data.parent, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(encoded(body).encode('utf-8'))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.data)
            parent = os.open(self.data.parent, os.O_DIRECTORY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def save(self, plan):
        epoch = plan.get('epoch')
        key = str(epoch)
        with self.mutex.open('a') as gate:
            fcntl.flock(gate, fcntl.LOCK_EX)
            body = self._read()
            body['plans'][key] = plan
            self._commit(body)
        return plan

    def get(self, epoch):
        with self.mutex.open('a') as gate:
            fcntl.flock(gate, fcntl.LOCK_SH)
            return self._read()['plans'].get(str(epoch))

    def release(self, epoch):
        with self.mutex.open('a') as gate:
            fcntl.flock(gate, fcntl.LOCK_EX)
            body = self._read()
            removed = body['plans'].pop(str(epoch), None) is not None
            if removed:
                self._commit(body)
            return {'epoch': epoch, 'released': removed}

    def all_plans(self):
        with self.mutex.open('a') as gate:
            fcntl.flock(gate, fcntl.LOCK_SH)
            return dict(self._read()['plans'])
