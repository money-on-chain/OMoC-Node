import asyncio
import types

import pytest

from oracle.src.ip_filter_loop import IpFilterLoop


class DummyOracleLoop:
    def __init__(self, blockchain_info):
        self._blockchain_info = blockchain_info

    async def get_full_blockchain_info(self):
        return self._blockchain_info


class DummyConf:
    ORACLE_BLOCKCHAIN_INFO_INTERVAL = 60


@pytest.mark.asyncio
async def test_ip_filter_loop_ignores_malformed_oracle_urls():
    blockchain_info = {
        "dummy": types.SimpleNamespace(
            selected_oracles=[
                types.SimpleNamespace(addr="0xabc", internetName="http://[")
            ]
        )
    }

    loop = IpFilterLoop(DummyOracleLoop(blockchain_info), DummyConf())

    result = await loop.run()

    assert result == 60
    assert loop.valid_ips == {}


@pytest.mark.asyncio
async def test_ip_filter_loop_removes_multiple_expired_ips():
    loop = IpFilterLoop(DummyOracleLoop({}), DummyConf())
    loop.valid_ips = {'192.0.2.1': 0, '192.0.2.2': 0}

    assert await loop.run() == 60
    assert loop.valid_ips == {}


@pytest.mark.asyncio
async def test_ip_filter_loop_keeps_valid_peer_when_dns_rejects_another(monkeypatch):
    blockchain_info = {
        'dummy': types.SimpleNamespace(selected_oracles=[
            types.SimpleNamespace(internetName='http://bad.example'),
            types.SimpleNamespace(internetName='http://good.example'),
        ])
    }
    loop = IpFilterLoop(DummyOracleLoop(blockchain_info), DummyConf())
    calls = []

    def resolve(host):
        calls.append(host)
        if host == 'bad.example':
            raise UnicodeError('bad hostname')
        return ['192.0.2.10']

    async def offload(executor, func, host):
        return resolve(host)

    monkeypatch.setattr(asyncio.get_running_loop(), 'run_in_executor', offload)
    assert await loop.run() == 60
    assert calls == ['bad.example', 'good.example']
    assert '192.0.2.10' in loop.valid_ips
