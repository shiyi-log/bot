"""在宿主机交接 Bot Web 流量。不会重载 Caddy 或启停任何容器。

先预热同项目的临时 Web 容器，pin 成功才可重建主容器，unpin 成功才可删除
临时容器。中断时保留两个后端，使用相同参数 inspect，确认后重试 pin/unpin。
仅在原临时站已退出或被移除、同版本主站健康时使用 recover。
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import fcntl
from hashlib import sha256
import http.client
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time


class SwitchError(Exception):
    """交接未获确认，调用方必须保留后端。"""


ACTIONS = ("inspect", "pin", "unpin", "recover")


def require(condition, message):
    if not condition:
        raise SwitchError(message)


@dataclass(frozen=True)
class Target:
    bridge: str
    host: str
    caddy: str = "bot-caddy-1"
    primary: str = "bot-bot-1"
    network: str = "bot_default"
    project: str = "bot"
    upstream: str = "bot"

    def __post_init__(self):
        for name in (self.bridge, self.caddy, self.primary, self.network, self.project):
            require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,126}", name), "容器或网络名称无效")
        label = r"[a-z][a-z0-9-]{0,62}"
        require(re.fullmatch(label, self.upstream) and self.upstream != "localhost", "上游必须是单个服务名")
        require(re.fullmatch(rf"{label}(?:\.{label})+", self.host), "站点域名无效")


@dataclass(frozen=True)
class Container:
    id: str
    ip: str
    network: str


def docker(*args):
    try:
        return subprocess.run(
            ["docker", *args], capture_output=True, timeout=10, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise SwitchError("Docker 命令失败，请检查容器及交接状态") from error


def container(target, role):
    # 只请求所需字段，不采集容器环境变量。
    fields = [
        ".Id", ".State.Running", ".Name", ".NetworkSettings.Ports",
        f'(index .NetworkSettings.Networks "{target.network}")',
        *(f'(index .Config.Labels "com.docker.compose.{key}")' for key in ("project", "service", "oneoff")),
    ]
    template = "\n".join("{{json " + field + "}}" for field in fields)
    name = getattr(target, role)
    raw = docker("container", "inspect", "--format", template, name)
    ident, running, actual, ports, net, project, service, oneoff = map(json.loads, raw.splitlines())
    require(
        running and actual == "/" + name and project == target.project
        and service == ("caddy" if role == "caddy" else target.upstream)
        and str(oneoff).lower() == ("true" if role == "bridge" else "false"),
        f"{role} 容器身份或运行状态异常",
    )
    require(net and re.fullmatch("[0-9a-f]{64}", ident) and re.fullmatch("[0-9a-f]{64}", net["NetworkID"]),
            f"{role} 网络身份异常")
    aliases = {alias.lower().rstrip(".") for alias in (net.get("Aliases") or []) + (net.get("DNSNames") or [])}
    if role == "bridge":
        require(not any((ports or {}).values()) and target.upstream not in aliases, "临时容器不得发布端口或接管服务别名")
    elif role == "primary":
        require(target.upstream in aliases, "主容器缺少上游服务别名")
    ip = IPv4Address(net["IPAddress"])
    require(any(ip in IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")),
            "容器地址不属于私网")
    return Container(ident, str(ip), net["NetworkID"])


def containers(target):
    nodes = [container(target, role) for role in ("caddy", "bridge", "primary")]
    require(len({node.network for node in nodes}) == 1 and len({node.ip for node in nodes}) == 3,
            "容器网络不一致或地址冲突")
    return nodes


@contextmanager
def locked(directory):
    require(directory.is_absolute() and directory.resolve() == directory, "状态目录必须使用无链接的绝对路径")
    directory.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        require(info.st_uid == os.geteuid() and not info.st_mode & 0o077, "状态目录必须由当前用户独占")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise SwitchError("另一交接操作正在运行") from error
        yield directory / "handoff.json", fd
    finally:
        os.close(fd)


def save(path, directory_fd, state):
    if state is None:
        path.unlink()
    else:
        with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as temp:
            json.dump(state, temp)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, path)
    os.fsync(directory_fd)


def read_hosts(caddy):
    # 容器内的 root 在只读挂载上也可能通过 test -w，另核对实际挂载选项。
    check = """
    while read -r id parent device root path options rest; do
        if test "$path" = /etc/hosts; then
            case ",$options," in
              *,rw,*) exec cat /etc/hosts ;;
            esac
        fi
    done < /proc/self/mountinfo
    exit 1
    """
    return docker("exec", "--user", "0", caddy.id, "sh", "-ec", check)


def initial_state(target, caddy, bridge, primary, hosts):
    for line in hosts.splitlines():
        aliases = line.partition(b"#")[0].lower().split()[1:]
        require(all(alias.rstrip(b".") != target.upstream.encode() for alias in aliases),
                "hosts 已有同名记录，拒绝覆盖")
    return {
        "target": asdict(target), "caddy": asdict(caddy), "bridge": asdict(bridge),
        "primary": primary.id, "size": len(hosts), "digest": sha256(hosts).hexdigest(),
    }


def pinned(state, hosts, tail):
    size = state["size"]
    require(
        isinstance(size, int) and 0 <= size <= len(hosts)
        and sha256(hosts[:size]).hexdigest() == state["digest"]
        and hosts[size:] in (b"", tail),
        "hosts 已被其他操作修改，保留原文件和交接状态",
    )
    return len(hosts) != size


# Docker 将 hosts 单独挂载，不能替换 inode。只允许追加一行或撤销已核验的原样尾行。
EDIT_HOSTS = """
test -f /etc/hosts && test ! -L /etc/hosts && test -w /etc/hosts || exit 1
command -v truncate >/dev/null
digest=$(sha256sum /etc/hosts)
test "$digest" = "$1  /etc/hosts"
case "$2" in
  pin) printf %s "$3" >> /etc/hosts ;;
  unpin) truncate -s "$3" /etc/hosts ;;
  *) exit 1 ;;
esac
"""


def change(caddy, hosts, tail, pin):
    docker(
        "exec", "--user", "0", caddy.id, "sh", "-ec", EDIT_HOSTS, "sh",
        sha256(hosts).hexdigest(), "pin" if pin else "unpin",
        tail.decode("ascii") if pin else str(len(hosts) - len(tail)),
    )
    expected = hosts + tail if pin else hosts[:-len(tail)]
    require(read_hosts(caddy) == expected, "写后核验失败，请保留两个后端")
    return expected


class LocalHTTPS(http.client.HTTPSConnection):
    def connect(self):
        # 固定连接本机入口，同时按真实域名发送 SNI 并验证证书。
        raw = socket.create_connection(("127.0.0.1", 443), self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def probe(target, ip=None):
    connection = (http.client.HTTPConnection(ip, 2000, timeout=3) if ip
                  else LocalHTTPS(target.host, timeout=3))
    try:
        connection.request("GET", "/deployment-health/", headers={"Host": target.host, "Connection": "close"})
        response = connection.getresponse()
        body = json.loads(response.read(4097))
        require(response.status == 200 and isinstance(body, dict) and body.get("status") == "ok"
                and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", str(body.get("version"))), "健康检查响应异常")
        return body["version"], response.getheader("X-Bot-Handoff")
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise SwitchError("健康检查失败") from error
    finally:
        connection.close()


def direct(target, node, bridge):
    version, marker = probe(target, node.ip)
    require(marker == (target.bridge if bridge else None), "后端交接标记异常")
    return version, marker


def drained(node):
    tables = docker("exec", node.id, "sh", "-ec",
                    "cat /proc/net/tcp; if test -f /proc/net/tcp6; then cat /proc/net/tcp6; fi")
    require(b"local_address" in tables, "无法核验旧端连接")
    for line in tables.splitlines():
        if b"local_address" not in line:
            fields = line.split()
            require(len(fields) >= 4, "TCP 连接状态格式异常")
            if fields[1].endswith(b":07D0") and fields[3] not in (b"06", b"0A"):
                return False
    return True


def wait_route(target, expected, old):
    # 仅当代理仍正常服务同一版本时才等待解析缓存过期，超时绝不强制断开连接。
    deadline = time.monotonic() + 60
    successes = 0
    while time.monotonic() < deadline:
        try:
            response = probe(target)
        except SwitchError:
            if old is not None:
                raise
            # 故障恢复时旧端已退出，代理缓存过期前可能仍在访问原地址。
            successes = 0
            time.sleep(0.5)
            continue
        require(response[0] == expected[0] and response[1] in (None, target.bridge), "代理返回未知版本或后端")
        successes = successes + 1 if response == expected and (old is None or drained(old)) else 0
        if successes >= 4:
            return
        time.sleep(0.5)
    raise SwitchError("等待代理切换或旧端连接排空超时")


def recovery_nodes(target, state):
    bridge = Container(**state["bridge"])
    require(re.fullmatch("[0-9a-f]{64}", bridge.id), "交接记录中临时站身份无效")
    status = docker("container", "ls", "--all", "--no-trunc", "--filter", f"id={bridge.id}",
                    "--format", "{{.ID}} {{.State}}").decode().strip()
    require(status in ("", f"{bridge.id} exited", f"{bridge.id} dead"), "原临时站仍可能运行，请使用 unpin")
    caddy, primary = container(target, "caddy"), container(target, "primary")
    require(caddy.network == primary.network == bridge.network and caddy.ip != primary.ip,
            "恢复时容器网络已变化")
    return caddy, bridge, primary


def switch(target, directory, action):
    require(action in ACTIONS, "不支持的交接操作")
    with locked(directory) as (path, fd):
        state = None
        if path.exists() or path.is_symlink():
            require(path.is_file() and not path.is_symlink(), "交接状态必须为普通文件")
            state = json.loads(path.read_bytes())
            require(isinstance(state, dict), "交接状态格式无效")
        recovering = action == "recover"
        require(not recovering or state is not None, "无可用于恢复的交接记录")
        caddy, bridge, primary = nodes = recovery_nodes(target, state) if recovering else containers(target)
        hosts = read_hosts(caddy)
        tail = f"\n{bridge.ip} {target.upstream} # bot-handoff-{bridge.id[:16]}\n".encode()
        if state is not None:
            require(
                state["target"] == asdict(target) and state["caddy"] == asdict(caddy)
                and state["bridge"] == asdict(bridge) and state["phase"] in ("pinning", "pinned", "unpinning"),
                "交接目标或容器发生变化",
            )
        else:
            state = initial_state(target, caddy, bridge, primary, hosts)
        current = pinned(state, hosts, tail)
        if action == "inspect":
            return {"pinned": current, "phase": state.get("phase", "idle")}
        if recovering:
            expected = (state["version"], None)
            require(direct(target, primary, False) == expected, "恢复主站版本与交接记录不符")
            require(recovery_nodes(target, state) == nodes, "恢复前容器发生变化")
            if current:
                hosts = change(caddy, hosts, tail, False)
            # 绝不把流量切回已退出的临时站。未确认时保留原始记录，允许重试。
            wait_route(target, expected, None)
            require(recovery_nodes(target, state) == nodes and read_hosts(caddy) == hosts
                    and direct(target, primary, False) == expected, "恢复后端或路由发生变化")
            save(path, fd, None)
            return {"pinned": False, "version": state["version"], "recovered": True}
        pin = action == "pin"
        new, old = (bridge, primary) if pin else (primary, bridge)
        expected = direct(target, new, pin)
        if pin:
            require(primary.id == state["primary"], "主容器已重建，请执行 unpin")
            require(direct(target, primary, False)[0] == expected[0], "临时站版本与主站不一致")
        if "phase" in state:
            require(state["version"] == expected[0], "镜像交接期间应用版本不能改变")
        else:
            require(probe(target) == (expected[0], None), "代理未指向健康主站")
            state["version"] = expected[0]
        state["phase"] = "pinning" if pin else "unpinning"
        save(path, fd, state)
        if pin != current:
            require(containers(target) == nodes, "写入前容器发生变化")
            hosts = change(caddy, hosts, tail, pin)
        try:
            wait_route(target, expected, old)
            require(containers(target) == nodes and read_hosts(caddy) == hosts, "交接期间容器或配置已变化")
            require(direct(target, new, pin) == expected, "后端健康响应已变化")
        except SwitchError:
            # 仅撤销本次变更；写入或身份不确定时保留日志，交由下一次操作核验。
            if pin != current and containers(target) == nodes and read_hosts(caddy) == hosts:
                require(direct(target, old, not pin)[0] == state["version"], "回退后端版本不一致")
                change(caddy, hosts, tail, not pin)
            raise
        if pin:
            save(path, fd, {**state, "phase": "pinned"})
        else:
            save(path, fd, None)
        return {"pinned": pin, "version": expected[0], "drained": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=ACTIONS)
    parser.add_argument("--bridge", required=True)
    parser.add_argument("--host", required=True)
    for name in ("caddy", "primary", "network", "project", "upstream"):
        parser.add_argument("--" + name, default=getattr(Target, name))
    parser.add_argument("--state-dir", type=Path, default=Path("/opt/bot/.web-handoff"))
    args = vars(parser.parse_args())
    action, directory = args.pop("action"), args.pop("state_dir")
    try:
        print(json.dumps(switch(Target(**args), directory, action)))
    except SwitchError as error:
        sys.exit(f"交接未确认，请保留两个后端。{error}")
    except (OSError, ValueError, KeyError, TypeError):
        sys.exit("交接状态读取或写入异常，请保留两个后端并检查状态目录与容器")


if __name__ == "__main__":
    main()
