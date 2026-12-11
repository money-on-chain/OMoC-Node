import asyncio
from concurrent.futures import ThreadPoolExecutor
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

DNS_CONCURRENCY = 4
DNS_UPDATE_TIMEOUT = 5


class IpFilterLoop(BgTaskExecutor):
    def __init__(self, oracle_loop: OracleLoop, conf: OracleConfiguration):
        self.oracle_loop = oracle_loop
        self.conf = conf
        self.valid_ips: typing.Dict[str, float] = {}
        self._dns_executor = ThreadPoolExecutor(max_workers=DNS_CONCURRENCY)
        self._dns_lookups: typing.Dict[str, asyncio.Future] = {}
        self._dns_cursor = 0
        super().__init__(name="IpFilterLoop", main=self.run)

    def stop_bg_task(self):
        super().stop_bg_task()
        for lookup in self._dns_lookups.values():
            lookup.cancel()
        self._dns_lookups.clear()
        self._dns_executor.shutdown(wait=False)

    def _finish_dns_lookups(self, hosts):
        for host, lookup in list(self._dns_lookups.items()):
            if not lookup.done():
                continue
            del self._dns_lookups[host]
            try:
                ips = lookup.result()
            except (socket.error, UnicodeError) as err:
                logger.error('Cannot resolve %r to a valid IP address %r', host, err)
                continue
            except asyncio.CancelledError:
                continue
            if host in hosts:
                for ip in ips:
                    self.valid_ips[ip] = time.time()

    async def run(self):
        info = await self.oracle_loop.get_full_blockchain_info()
        hosts = set()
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

                name = parsed.host
                if not name:
                    logger.error("Cannot resolve oracle URL %r: missing host" % oracle.internetName)
                    continue
                hosts.add(name)

        self._finish_dns_lookups(hosts)
        ordered_hosts = sorted(hosts)
        if ordered_hosts:
            start = self._dns_cursor % len(ordered_hosts)
            for offset in range(len(ordered_hosts)):
                if len(self._dns_lookups) >= DNS_CONCURRENCY:
                    break
                index = (start + offset) % len(ordered_hosts)
                host = ordered_hosts[index]
                if host in self._dns_lookups:
                    continue
                self._dns_lookups[host] = asyncio.get_running_loop().run_in_executor(
                    self._dns_executor, helpers.get_ip_addresses, host)
                self._dns_cursor = index + 1
        active_lookups = [lookup for host, lookup in self._dns_lookups.items() if host in hosts]
        if active_lookups:
            await asyncio.wait(active_lookups, timeout=DNS_UPDATE_TIMEOUT)
            self._finish_dns_lookups(hosts)
        #  purge the cache
        now = time.time()
        _keys = list(self.valid_ips.keys())
        for ip in _keys:
            if now - self.valid_ips[ip] > self.conf.ORACLE_BLOCKCHAIN_INFO_INTERVAL * 2:
                del self.valid_ips[ip]
        logger.debug("Accepting connections from %r" %
                     list(self.valid_ips.keys()))
        return self.conf.ORACLE_BLOCKCHAIN_INFO_INTERVAL

    def is_valid_ip(self, ip):
        return ip in self.valid_ips
