import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from eth_abi import encode_abi
from web3._utils.abi import collapse_if_tuple

from common.services.blockchain import BlockChainContract, BCError, is_error
from common.services.coin_pair_price_service import BaseCoinPairService
from common.services.eternal_storage_service import EternalStorageService
from common.services.info_getter_service import InfoGetterService
from common.services.oracle_manager_service import OracleManagerService
from common.services.oracle_dao import CoinPair, RoundInfo
from oracle.src.oracle_blockchain_info_loop import OracleBlockchainInfoLoop
from oracle.src.oracle_service import OracleService


ADDR1 = '0x610Bb1573d1046FCb8A70Bbbd395754cD57C2b60'
ADDR2 = '0x855FA758c77D68a04990E992aA4dcdeF899F654A'


@pytest.fixture(autouse=True)
def inline_contract_calls(monkeypatch):
    async def run_inline(func):
        return func()

    monkeypatch.setattr('common.services.blockchain.run_in_executor', run_inline)


def contract_response(interface, method, values):
    path = Path(__file__).parents[2] / 'build' / 'contracts' / interface
    abi = json.loads(path.read_text())['abi']
    outputs = next(x['outputs'] for x in abi if x.get('name') == method)
    types = [collapse_if_tuple(x).replace('string', 'bytes') for x in outputs]
    encoded = encode_abi(types, values)
    fake_contract = SimpleNamespace(abi=abi, encodeABI=lambda **kw: '0x12345678')
    fake_eth = SimpleNamespace(call=lambda tx: encoded)
    contract = object.__new__(BlockChainContract)
    contract._addr = ADDR1
    contract._contract = fake_contract
    contract._blockchain = SimpleNamespace(W3=SimpleNamespace(eth=fake_eth))
    return contract


def test_server_info_keeps_other_selected_oracles_with_invalid_utf8():
    selected = [(1, 2, ADDR1, ADDR1, b'http://good.example'),
                (1, 2, ADDR2, ADDR2, b'http://bad\xff.example')]
    data = (7, 8, 9, 10, selected, 11, 12, 13, b'\0' * 32, 14)
    contract = contract_response('IOracleInfoGetter.json', 'getOracleServerInfo', [data])
    getter = InfoGetterService(contract)
    result = asyncio.run(getter.get_oracle_server_info(SimpleNamespace(addr=ADDR1),
                                                        SimpleNamespace(addr=ADDR2)))
    assert result[4][0][4] == 'http://good.example'
    assert result[4][1][4] == ''
    assert result[4][1][2] == ADDR2
    assert result[5:] == data[5:]


def test_registration_and_enumeration_decode_url_independently():
    manager = OracleManagerService(contract_response(
        'IOracleManager.json', 'getRegisteredOracleAtIndex',
        [ADDR1, ADDR2, b'http://bad\xff.example']))
    listed = asyncio.run(manager.get_registered_oracle_at_index(0))
    assert listed == (ADDR1, ADDR2, '')

    manager = OracleManagerService(contract_response(
        'IOracleManager.json', 'getOracleRegistrationInfo',
        [b'http://good.example', 25, ADDR1]))
    registration = asyncio.run(manager.get_oracle_registration_info(ADDR2))
    assert registration.internetName == 'http://good.example'
    assert registration.addr == ADDR2

    manager = OracleManagerService(contract_response(
        'IOracleManager.json', 'getOracleRegistrationInfo',
        [b'http://bad\xff.example', 25, ADDR1]))
    registration = asyncio.run(manager.get_oracle_registration_info(ADDR2))
    assert registration.internetName == ''
    assert registration.stake == 25


def test_enumeration_uses_oracle_address_and_keeps_valid_peer():
    class Manager:
        async def get_registered_oracles_len(self):
            return 2

        async def get_registered_oracle_at_index(self, index):
            return (ADDR1, [ADDR1, ADDR2][index], '')

        async def get_oracle_registration_info(self, address):
            return SimpleNamespace(addr=address, internetName={ADDR1: '', ADDR2: 'http://good.example'}[address])

    factory = SimpleNamespace(get_oracle_manager=lambda address: Manager())
    result = asyncio.run(OracleService(factory, ADDR1, None).get_all_oracles_info())
    assert result[ADDR1].internetName == ''
    assert result[ADDR2].internetName == 'http://good.example'


def test_oversized_url_is_ignored_without_losing_other_fields():
    manager = OracleManagerService(contract_response(
        'IOracleManager.json', 'getOracleRegistrationInfo',
        [b'x' * 2049, 25, ADDR1]))
    registration = asyncio.run(manager.get_oracle_registration_info(ADDR2))
    assert registration.internetName == ''
    assert registration.stake == 25


def test_invalid_coinpair_does_not_abort_discovery():
    class Manager(OracleManagerService):
        async def oracle_manager_call(self, method, *args, **kw):
            if method == 'getCoinPairCount':
                return 3
            return [b'BTCUSD', b'\xff', b'\0' * 32][args[0]]

    manager = Manager(None)
    pairs = asyncio.run(manager.get_all_coin_pair())
    assert [str(pair) for pair in pairs] == ['BTCUSD']
    assert CoinPair.shorter('') == ''


def test_round_info_repr_handles_out_of_range_timestamp():
    info = RoundInfo(1, 2, 10 ** 30, 3, [], [])
    assert '1000000000000000000000000000000' in repr(info)


def test_big_request_error_uses_parallel_fallback():
    coin_pair = CoinPair('BTCUSD')
    cps = SimpleNamespace(coin_pair=coin_pair, is_info_service_available=lambda: True)
    conf = SimpleNamespace()
    calls = []

    async def big():
        calls.append('big')
        return None

    async def parallel():
        calls.append('parallel')
        return 'fresh snapshot'

    async def check():
        loop = OracleBlockchainInfoLoop(conf, cps)
        loop._get_blocking_one_big_request = big
        loop._get_blocking_parallel_requests = parallel
        await loop.force_update()
        assert calls == ['big', 'parallel']
        assert loop.get() == 'fresh snapshot'

    asyncio.run(check())


def test_round_error_is_returned_without_attribute_error():
    class Service(BaseCoinPairService):
        async def coin_pair_call(self, method, *args, **kwargs):
            if method == 'getRoundInfo':
                return BCError.Get('round unavailable')
            return (3, True)

    result = asyncio.run(Service(None).get_oracle_round_info(ADDR1))
    assert is_error(result)
    assert result.error == 'round unavailable'


def test_unrepresentable_registry_decimal_returns_error():
    class Storage(EternalStorageService):
        async def registry_call(self, method, text):
            return (1, 10 ** 20)

    result = asyncio.run(Storage(None).get_decimal('test'))
    assert is_error(result)
