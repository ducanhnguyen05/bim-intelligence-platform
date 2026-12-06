"""Sockets of the model server's whole process tree (llm/serve.pid): listeners and peers, flagged if not loopback.
Exit 1 if any is not. Used since CP3.1; run with the vLLM environment's Python (psutil):

    /home/user/persistent/llm/venv/bin/python -I bench/ai/cp4/netcheck.py
"""
import ipaddress
import sys

import psutil

root = psutil.Process(int(open("/home/user/persistent/llm/serve.pid").read()))
procs = [root, *root.children(recursive=True)]
listen, peers = [], []
for p in procs:
    try:
        conns = p.net_connections(kind="inet")
    except (psutil.AccessDenied, psutil.NoSuchProcess):
        continue
    for c in conns:
        if c.status == psutil.CONN_LISTEN:
            listen.append((c.laddr.ip, c.laddr.port, p.pid))
        elif c.raddr:
            peers.append((c.raddr.ip, c.raddr.port, p.pid))
loop = lambda ip: ipaddress.ip_address(ip.split("%")[0]).is_loopback  # noqa: E731
for ip, port, pid in sorted(set(listen)):
    print(f"listen {ip}:{port} pid {pid}")
print(f"processes in tree: {len(procs)}")
print("listeners not on loopback:", [f"{i}:{p}" for i, p, _ in listen if not loop(i)] or "none")
print("non-loopback peers:", sorted({f"{i}:{p}" for i, p, _ in peers if not loop(i)}) or "none")
sys.exit(1 if any(not loop(i) for i, _, _ in listen + peers) else 0)
