import asyncio
import logging
import socket
import time
import typing

import urllib3
from urllib3.exceptions import LocationParseError

from common import helpers
from common.bg_task_executor import BgTaskExecutor
from oracle.src.oracle_configuration import OracleConfiguration
from oracle.src.oracle_loop import OracleLoop

logger = logging.getLogger(__name__)


class IpFilterLoop(BgTaskExecutor):
    def __init__(self, oracle_loop: OracleLoop, conf: OracleConfiguration):
        self.oracle_loop = oracle_loop
        self.conf = conf
        self.valid_ips: typing.Dict[str, float] = {}
        super().__init__(name="IpFilterLoop", main=self.run)

    async def run(self):
        now = time.time()
        info = await self.oracle_loop.get_full_blockchain_info()
        # Populate the cache with new info
        for bi in info.values():
            # Can happen during startup
            if bi is None:
                continue
            for oracle in bi.selected_oracles:
                if not oracle.internetName:
                    continue
                try:
                    parsed = urllib3.util.parse_url(oracle.internetName)
                except (LocationParseError, ValueError, TypeError) as err:
                    logger.error("Cannot parse oracle URL %r: %r" % (oracle.internetName, err))
                    continue

                try:
                    name = parsed.host
                    if not name:
                        logger.error("Cannot resolve oracle URL %r: missing host" % oracle.internetName)
                        continue
                    for ip in await asyncio.wait_for(
                            asyncio.get_running_loop().run_in_executor(
                                None, helpers.get_ip_addresses, name), timeout=5):
                        self.valid_ips[ip] = now
                except (socket.error, UnicodeError, asyncio.TimeoutError) as e:
                    logger.error("Cannot resolve %r to a valid IP address %r" %
                                 (name, e))
        #  purge the cache
        _keys = list(self.valid_ips.keys())
        for ip in _keys:
            if now - self.valid_ips[ip] > self.conf.ORACLE_BLOCKCHAIN_INFO_INTERVAL * 2:
                del self.valid_ips[ip]
        logger.debug("Accepting connections from %r" %
                     list(self.valid_ips.keys()))
        return self.conf.ORACLE_BLOCKCHAIN_INFO_INTERVAL

    def is_valid_ip(self, ip):
        return ip in self.valid_ips
