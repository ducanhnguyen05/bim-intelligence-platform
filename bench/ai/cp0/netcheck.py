"""List TCP/UDP sockets owned by given pids via /proc (no ss/netstat on this VM)."""
import os, socket, struct, sys

def inodes(pid):
    out = set()
    for fd in os.listdir(f"/proc/{pid}/fd"):
        try:
            t = os.readlink(f"/proc/{pid}/fd/{fd}")
        except OSError:
            continue
        if t.startswith("socket:["):
            out.add(t[8:-1])
    return out

def addr(h, v6):
    ip, port = h.split(":")
    b = bytes.fromhex(ip)
    if v6:
        b = b"".join(struct.pack("<I", w) for w in struct.unpack(">4I", b))
        return f"[{socket.inet_ntop(socket.AF_INET6, b)}]:{int(port, 16)}"
    return f"{socket.inet_ntoa(struct.pack('<I', int(ip, 16)))}:{int(port, 16)}"

STATES = {"0A": "LISTEN", "01": "ESTABLISHED", "06": "TIME_WAIT", "02": "SYN_SENT", "07": "CLOSE"}
pids = [p for p in sys.argv[1:]]
own = {}
for p in pids:
    for i in inodes(p):
        own[i] = p
rows = []
for f, v6 in (("tcp", False), ("tcp6", True), ("udp", False), ("udp6", True)):
    for line in open(f"/proc/net/{f}").read().splitlines()[1:]:
        c = line.split()
        if c[9] in own:
            rows.append((f, addr(c[1], v6), addr(c[2], v6), STATES.get(c[3], c[3]), own[c[9]]))
for r in rows:
    print(*r)
ext = [r for r in rows if not any(r[2].startswith(x) for x in ("127.", "0.0.0.0:0", "[::1]", "[::]:0", "[::ffff:127."))]
print("non-loopback peers:", ext or "none")
lis = [r for r in rows if r[3] == "LISTEN" and not (r[1].startswith("127.") or r[1].startswith("[::1]"))]
print("listeners not on loopback:", lis or "none")
