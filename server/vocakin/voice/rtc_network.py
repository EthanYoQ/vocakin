"""WebRTC 的 UDP 端口范围与公网地址通告。

aioice 0.15 收集本机候选地址时绑定 (address, 0)，端口由系统随机分配，aiortc 和 pipecat 都没有端口范围配置。
服务器防火墙只能放行一段固定端口，所以把 aioice.ice 模块看到的 asyncio 换成代理：
它创建 UDP 端点时，端口 0 改为在范围内逐个尝试，其他调用原样转给真实事件循环。

云服务器的网卡只有内网地址，公网 IP 由 1:1 NAT 映射（端口不变）。
应答 SDP 里的 IPv4 host 候选地址改写成配置的公网 IP，浏览器才能连回来。
"""

import asyncio
import ipaddress
import random
import re

import aioice.ice


class _PortRangeLoop:
    def __init__(self, loop: asyncio.AbstractEventLoop, ports: range):
        self._loop = loop
        self._ports = ports

    def __getattr__(self, name):
        return getattr(self._loop, name)

    async def create_datagram_endpoint(self, protocol_factory, local_addr=None, **kwargs):
        if not local_addr or local_addr[1] != 0:
            return await self._loop.create_datagram_endpoint(protocol_factory, local_addr=local_addr, **kwargs)
        # 随机起点，避免并发会话总在同几个端口上冲突重试
        start = random.randrange(len(self._ports))
        last_error: OSError | None = None
        for i in range(len(self._ports)):
            port = self._ports[(start + i) % len(self._ports)]
            try:
                return await self._loop.create_datagram_endpoint(
                    protocol_factory, local_addr=(local_addr[0], port), **kwargs)
            except OSError as e:
                last_error = e
        raise OSError(f"UDP 端口 {self._ports.start}-{self._ports.stop - 1} 已全部占用") from last_error


class _AsyncioWithPortRange:
    def __init__(self, ports: range):
        self._ports = ports

    def __getattr__(self, name):
        return getattr(asyncio, name)

    def get_running_loop(self) -> _PortRangeLoop:
        return _PortRangeLoop(asyncio.get_running_loop(), self._ports)


def limit_ice_ports(port_min: int, port_max: int) -> None:
    """之后新建的 WebRTC 连接只用 port_min 到 port_max（含）的 UDP 端口。可重复调用，以最后一次为准。"""
    if not 0 < port_min <= port_max < 65536:
        raise ValueError(f"UDP 端口范围不合法：{port_min}-{port_max}")
    aioice.ice.asyncio = _AsyncioWithPortRange(range(port_min, port_max + 1))


_HOST_CANDIDATE = re.compile(r"^(a=candidate:\S+ \d+ udp \d+ )(\S+)( \d+ typ host)", re.IGNORECASE)


def announce_public_ip(sdp: str, public_ip: str) -> str:
    """把 SDP 里 IPv4 的 host 候选地址和连接地址换成公网 IP；IPv6、中继等候选不动。"""

    def is_ipv4(addr: str) -> bool:
        try:
            return ipaddress.ip_address(addr).version == 4
        except ValueError:
            return False

    lines = []
    for line in sdp.split("\r\n"):
        m = _HOST_CANDIDATE.match(line)
        if m and is_ipv4(m.group(2)):
            line = m.group(1) + public_ip + m.group(3) + line[m.end():]
        elif line.startswith("c=IN IP4 "):
            line = f"c=IN IP4 {public_ip}"
        lines.append(line)
    return "\r\n".join(lines)
