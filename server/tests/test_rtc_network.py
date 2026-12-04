import asyncio
import re
import socket

import aioice.ice
import pytest
from aiortc import RTCPeerConnection
from aiortc.mediastreams import AudioStreamTrack
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection

from vocakin.voice.rtc_network import announce_public_ip, limit_ice_ports


@pytest.fixture
def restore_aioice():
    original = aioice.ice.asyncio
    yield
    aioice.ice.asyncio = original


def candidate_ports(sdp: str) -> list[int]:
    return [int(m.group(1)) for m in re.finditer(r"^a=candidate:\S+ \d+ udp \d+ \S+ (\d+) typ", sdp, re.M)]


async def test_answer_candidates_use_only_the_configured_ports(restore_aioice):
    limit_ice_ports(41230, 41239)
    browser = RTCPeerConnection()
    browser.addTrack(AudioStreamTrack())
    browser.createDataChannel("chat")
    await browser.setLocalDescription(await browser.createOffer())
    server = SmallWebRTCConnection()
    try:
        await server.initialize(sdp=browser.localDescription.sdp, type="offer")
        sdp = server.get_answer()["sdp"]
        ports = candidate_ports(sdp)
        assert ports, "应答里应有候选地址"
        assert all(41230 <= p <= 41239 for p in ports), ports
        announced = announce_public_ip(sdp, "203.0.113.7")
        hosts = re.findall(r"^a=candidate:\S+ \d+ udp \d+ (\S+) \d+ typ host", announced, re.M)
        assert hosts and all(h == "203.0.113.7" or ":" in h for h in hosts), hosts
        assert candidate_ports(announced) == ports
    finally:
        await server.disconnect()
        await browser.close()


async def test_full_port_range_is_an_error_not_a_random_port(restore_aioice):
    taken = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    taken.bind(("127.0.0.1", 0))
    port = taken.getsockname()[1]
    limit_ice_ports(port, port)
    try:
        loop = aioice.ice.asyncio.get_running_loop()
        with pytest.raises(OSError, match="已全部占用"):
            await loop.create_datagram_endpoint(asyncio.DatagramProtocol, local_addr=("127.0.0.1", 0))
    finally:
        taken.close()


def test_bad_port_range_is_rejected():
    with pytest.raises(ValueError):
        limit_ice_ports(40100, 40000)


ANSWER = "\r\n".join([
    "v=0",
    "c=IN IP4 172.18.0.5",
    "a=candidate:1 1 udp 2130706431 172.18.0.5 40007 typ host",
    "a=candidate:2 1 udp 2130706431 172.17.0.1 40031 typ host",
    "a=candidate:3 1 udp 2130706431 fe80::1 40044 typ host",
    "a=candidate:4 1 udp 1694498815 43.108.20.246 40007 typ srflx raddr 172.18.0.5 rport 40007",
    "",
])


def test_public_ip_replaces_ipv4_host_candidates_only():
    out = announce_public_ip(ANSWER, "43.108.20.246").split("\r\n")
    assert out[1] == "c=IN IP4 43.108.20.246"
    assert out[2] == "a=candidate:1 1 udp 2130706431 43.108.20.246 40007 typ host"
    assert out[3] == "a=candidate:2 1 udp 2130706431 43.108.20.246 40031 typ host"
    assert out[4] == "a=candidate:3 1 udp 2130706431 fe80::1 40044 typ host"
    assert out[5].endswith("typ srflx raddr 172.18.0.5 rport 40007")
    assert out[-1] == ""
