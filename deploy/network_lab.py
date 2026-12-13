"""Packet tests confined to a fresh Linux network namespace and its own peers."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

SERVER = """
import socket, sys, threading
def serve(host, port, protocol):
    family = socket.AF_INET6 if ':' in host else socket.AF_INET
    datagram = protocol == 'udp'
    with socket.socket(family, socket.SOCK_DGRAM if datagram else socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((host, port))
        if datagram:
            while True:
                _, peer = server.recvfrom(1024)
                server.sendto(b'MediaSmith lab', peer)
        server.listen(10)
        while True:
            peer, _ = server.accept()
            with peer:
                peer.sendall(b'MediaSmith lab')
for entry in sys.argv[1:]:
    host, port, *protocol = entry.split('/')
    threading.Thread(target=serve, args=(host, int(port), protocol[0] if protocol else 'tcp')).start()
"""
PROBE = """
import socket, sys
host, port = sys.argv[1], int(sys.argv[2])
try:
    if sys.argv[3] == 'udp':
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer:
            peer.settimeout(1.5)
            peer.connect((host, port))
            peer.send(b'Mire')
            value = peer.recv(64)
    else:
        with socket.create_connection((host, port), timeout=1.5) as peer:
            value = peer.makefile('rb').read(len(b'MediaSmith lab'))
    if value != b'MediaSmith lab':
        raise SystemExit(3)
except OSError:
    raise SystemExit(2)
"""


def command(*args, node=None):
    prefix = [] if node is None else ["nsenter", f"--net=/proc/{node.pid}/ns/net", "--"]
    return [*prefix, *map(str, args)]


def run(*args, node=None, **options):
    return subprocess.run(command(*args, node=node), check=True, text=True, timeout=15, **options)


class Lab:
    def __init__(self):
        self.children = []
        self.network = os.readlink("/proc/self/ns/net")

    def spawn(self, args, **options):
        process = subprocess.Popen(args, **options)
        self.children.append(process)
        return process

    def bridge(self, name, address):
        run("ip", "link", "add", name, "type", "bridge")
        run("ip", "addr", "add", address, "dev", name)
        run("ip", "link", "set", name, "up")

    def node(self, label, bridge, address, gateway=None):
        process = self.spawn(["unshare", "--net", "--", "sleep", "600"])
        for _ in range(100):
            if process.poll() is not None:
                raise RuntimeError("unshare a échoué pour un service factice")
            if os.readlink(f"/proc/{process.pid}/ns/net") != self.network:
                break
            time.sleep(0.02)
        else:
            raise RuntimeError("espace réseau factice indisponible")
        external, internal = f"v-{label}", f"p-{label}"
        run("ip", "link", "add", external, "type", "veth", "peer", "name", internal)
        run("ip", "link", "set", internal, "netns", process.pid)
        run("ip", "link", "set", external, "master", bridge)
        run("ip", "link", "set", external, "up")
        self.address(process, internal, address)
        run("ip", "link", "set", "lo", "up", node=process)
        run("ip", "link", "set", internal, "up", node=process)
        if gateway:
            run("ip", "route", "add", "default", "via", gateway, node=process)
        return process

    @staticmethod
    def address(node, interface, value):
        options = ["nodad"] if ":" in value else []
        run("ip", "addr", "add", value, "dev", interface, *options, node=node)

    def listen(self, node, *services):
        self.spawn(command(sys.executable, "-u", "-c", SERVER, *services, node=node),
                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    @staticmethod
    def probe(node, address, port, protocol="tcp"):
        return subprocess.run(command(sys.executable, "-c", PROBE, address, port, protocol, node=node),
                              check=False, timeout=4, capture_output=True).returncode

    def close(self):
        for child in reversed(self.children):
            if child.poll() is None:
                child.terminate()
        for child in reversed(self.children):
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def audit_network(lab, workspace):
    run("ip", "link", "set", "lo", "up")
    run("sysctl", "-q", "-w", "net.ipv4.ip_forward=1", "net.ipv6.conf.all.forwarding=1")
    for bridge, address in (("ms-proxy", "172.30.94.1/28"), ("ms-egress", "172.30.95.1/28"),
                            ("ms-db", "172.30.96.1/28"), ("ms-wan", "198.18.12.1/30")):
        lab.bridge(bridge, address)
    worker = lab.node("worker", "ms-egress", "172.30.95.2/28", "172.30.95.1")
    lateral = lab.node("lateral", "ms-egress", "172.30.95.4/28")
    proxy = lab.node("proxy", "ms-proxy", "172.30.94.2/28")
    web = lab.node("web", "ms-proxy", "172.30.94.3/28")
    database = lab.node("db", "ms-db", "172.30.96.5/28", "172.30.96.1")
    setup = lab.node("setup", "ms-db", "172.30.96.2/28")
    out = lab.node("wan", "ms-wan", "198.18.12.2/30", "198.18.12.1")
    # These addresses exist only behind veth devices in this disposable namespace.
    for address in ("93.184.216.34", "93.184.216.35", "9.9.9.9", "169.254.169.254"):
        lab.address(out, "p-wan", address + "/32")
        run("ip", "route", "add", address + "/32", "dev", "ms-wan")
    lab.address(None, "ms-egress", "fd95::1/64")
    lab.address(None, "ms-db", "fd96::1/64")
    lab.address(worker, "p-worker", "fd95::2/64")
    lab.address(database, "p-db", "fd96::5/64")
    run("ip", "-6", "route", "add", "default", "via", "fd95::1", node=worker)
    run("ip", "-6", "route", "add", "default", "via", "fd96::1", node=database)
    # The second address is a fake public alias translated before the filter.
    run("nft", "-f", "-", input="""table ip mediasmith_lab_nat {
        chain prerouting {
            type nat hook prerouting priority dstnat; policy accept;
            ip daddr 93.184.216.36 tcp dport 443 dnat to 93.184.216.34
        }
    }""")
    lab.listen(None, "172.30.95.1/443")
    lab.listen(out, "93.184.216.34/443", "93.184.216.34/8443", "93.184.216.35/443", "9.9.9.9/53",
               "9.9.9.9/53/udp", "169.254.169.254/443")
    lab.listen(lateral, "172.30.95.4/443")
    lab.listen(proxy, "172.30.94.2/443")
    lab.listen(web, "172.30.94.3/8000")
    lab.listen(database, "172.30.96.5/443", "172.30.96.5/5432", "fd96::5/443")
    scenarios = (
        ("proxy vers le web", proxy, "172.30.94.3", 8000, "tcp", True),
        ("web vers le proxy", web, "172.30.94.2", 443, "tcp", False),
        ("worker vers le WAN factice", worker, "93.184.216.34", 443, "tcp", True),
        ("port DNS du résolveur factice en TCP", worker, "9.9.9.9", 53, "tcp", True),
        ("port DNS du résolveur factice en UDP", worker, "9.9.9.9", 53, "udp", True),
        ("WAN sur un autre port", worker, "93.184.216.34", 8443, "tcp", False),
        ("alias public du site", worker, "93.184.216.35", 443, "tcp", False),
        ("alias public redirigé par DNAT", worker, "93.184.216.36", 443, "tcp", False),
        ("IP de l’hôte factice", worker, "172.30.95.1", 443, "tcp", False),
        ("réseau privé IPv4", worker, "172.30.96.5", 443, "tcp", False),
        ("réseau privé IPv6", worker, "fd96::5", 443, "tcp", False),
        ("adresse de métadonnées factice", worker, "169.254.169.254", 443, "tcp", False),
        ("flux latéral du worker", worker, "172.30.95.4", 443, "tcp", False),
        ("setup vers PostgreSQL factice sur son pont", setup, "172.30.96.5", 5432, "tcp", True),
    )
    for label, node, address, port, protocol, _ in scenarios:
        for _ in range(6):
            if lab.probe(node, address, port, protocol) == 0:
                break
            time.sleep(0.1)
        else:
            raise RuntimeError(f"témoin positif indisponible pour {label}")
    model = Path("deploy/firewall.nft").read_text(encoding="utf-8").replace('define wan = "eth0"', 'define wan = "ms-wan"')
    model = model.replace('set site_v4 {', 'set site_v4 {\n        elements = { 93.184.216.35, 93.184.216.36 }')
    policy = workspace / "lab-firewall.nft"
    policy.write_text(model, encoding="utf-8")
    run("nft", "--check", "--file", policy)
    run("nft", "--file", policy)
    passed = lab.probe(worker, "93.184.216.34", 443) == 2 and lab.probe(worker, "9.9.9.9", 53, "udp") == 2
    print(f"{'VALIDÉ' if passed else 'ÉCHEC'} | Sortie fermée dans la configuration initiale")
    run("nft", "add", "element", "inet", "mediasmith_guard", "egress_workers", "{ 172.30.95.2 }")
    for label, node, address, port, protocol, allowed in scenarios:
        ok = lab.probe(node, address, port, protocol) == (0 if allowed else 2)
        passed &= ok
        print(f"{'VALIDÉ' if ok else 'ÉCHEC'} | {label}")
    return 0 if passed else 1


def main():
    parent = os.getppid()
    if (len(sys.argv) != 2 or sys.argv[1] != str(parent)
            or os.readlink(f"/proc/{parent}/ns/net") == os.readlink("/proc/self/ns/net")):
        raise RuntimeError("refus de lancer la maquette dans l’espace réseau d’origine")
    inventory = json.loads(run("ip", "-j", "link", "show", capture_output=True).stdout)
    if [link["ifname"] for link in inventory] != ["lo"]:
        raise RuntimeError("la maquette exige un espace neuf contenant uniquement la boucle locale")
    lab = Lab()
    try:
        with TemporaryDirectory(prefix="mediasmith-netlab-") as work:
            return audit_network(lab, Path(work))
    finally:
        lab.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"NON VÉRIFIÉ | Maquette isolée interrompue · {error}", file=sys.stderr)
        sys.exit(2)
