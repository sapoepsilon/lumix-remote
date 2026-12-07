#!/usr/bin/env python3
"""Check that the docs still match the code (stdlib only, no camera, no network).

    python3 scripts/check-docs.py        # exit 1 on any failure

What it checks:
  links       relative Markdown links (and #anchors) in *.md resolve
  paths       backticked repo paths (lumix/..., docs/..., scripts/...) exist
  citations   "docs/X.md section N" in code/docs points at an existing "## N." heading
  api         every /api/... endpoint named in README/docs is registered in server/
  flags       every --flag in docs/emulator.md exists in emulator/__main__.py;
              server flags in README/docs exist in server/__main__.py
  constants   protocol facts stated in docs equal the code: advertised BLE state
              enum, sleep/fast state groups, connect types, GATT ids, live-view
              JPEG offset, model-profile fields, default server port
"""

from __future__ import annotations

import dataclasses
import glob
import os
import re
import struct
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True

# Gitignored, local-only directories docs may mention (never in a checkout).
LOCAL_ONLY = ("logs/", "probe-results/", "evidence/qa-", ".venv", "/tmp/")

failures: list[str] = []


def fail(check: str, msg: str) -> None:
    failures.append("%-9s %s" % (check, msg))


def tracked(pattern: str) -> list[str]:
    out = subprocess.run(["git", "ls-files", pattern], capture_output=True, text=True).stdout
    return [p for p in out.splitlines() if p]


MD = sorted(set(tracked("*.md")))
CODE = sorted(set(tracked("*.py") + tracked("*.sh") + tracked("*.js") + tracked("*.swift")))


def read(p: str) -> str:
    with open(p, encoding="utf-8") as f:
        return f.read()


def slug(heading: str) -> str:
    """GitHub's heading anchor."""
    s = heading.strip().lower()
    s = re.sub(r"[^\w\- ]", "", s)
    return s.replace(" ", "-")


def anchors(md_path: str) -> set[str]:
    seen: dict[str, int] = {}
    out = set()
    in_code = False
    for line in read(md_path).splitlines():
        if line.startswith("```"):
            in_code = not in_code
        if in_code:
            continue
        m = re.match(r"#{1,6}\s+(.*)", line)
        if m:
            s = slug(m.group(1))
            n = seen.get(s, 0)
            out.add(s if n == 0 else "%s-%d" % (s, n))
            seen[s] = n + 1
    return out


def prose(text: str) -> str:
    """Markdown without fenced code blocks."""
    return re.sub(r"```.*?```", "", text, flags=re.S)


# --- links -----------------------------------------------------------------
for md in MD:
    for target in re.findall(r"\]\(([^)\s]+)\)", prose(read(md))):
        if re.match(r"[a-z]+:", target):
            continue
        path, _, frag = target.partition("#")
        dest = os.path.normpath(os.path.join(os.path.dirname(md), path)) if path else md
        if not os.path.exists(dest):
            fail("links", "%s -> %s (missing file)" % (md, target))
        elif frag and dest.endswith(".md") and frag not in anchors(dest):
            fail("links", "%s -> %s (missing anchor)" % (md, target))

# --- paths -----------------------------------------------------------------
PATH_RE = re.compile(r"`((?:lumix|lumixcli|server|emulator|scripts|tools|docs|bin|macos|evidence)/[\w./*-]*)`")
for md in MD:
    for p in PATH_RE.findall(read(md)):
        p = p.rstrip(".,:")
        if p.startswith(LOCAL_ONLY) or "<" in p:
            continue
        if not glob.glob(p):
            fail("paths", "%s: `%s` does not exist" % (md, p))

# --- citations: "docs/X.md section N" ---------------------------------------
CITE_RE = re.compile(
    r"(?:docs/)?([\w-]+\.md)\)?,?\s+(?:section|sections|s|§)\s*(\d+[a-z]?)(?:\s*-\s*(\d+))?")
for src in CODE + MD:
    for m in CITE_RE.finditer(read(src)):
        doc = os.path.join("docs", m.group(1))
        if not os.path.exists(doc):
            continue
        heads = re.findall(r"^#{2,3}\s+(\d+[a-z]?)\.", read(doc), flags=re.M)
        lo, hi = m.group(2), m.group(3)
        wanted = [lo] if not hi else [str(n) for n in range(int(lo), int(hi) + 1)]
        for w in wanted:
            if w not in heads:
                fail("citations", "%s cites %s section %s, no such heading" % (src, doc, w))

# --- api endpoints ------------------------------------------------------------
def norm(path: str) -> str:
    path = re.split(r"[?\[]", path)[0].rstrip("/")
    path = re.sub(r"\{[^}]*\}|<[^>]*>", "{}", path)
    return re.sub(r"^/api/cameras/[\w-]+/", "/api/cameras/{}/", path)   # example ids


def variants(path: str) -> list[str]:
    """`/api/liveview.jpg|.mjpg` -> both; `/api/cameras/{id}/...` -> its prefix."""
    head, *alts = path.split("|")
    out = [head] + [head.rsplit(".", 1)[0] + a for a in alts if a.startswith(".")]
    out = [re.sub(r"(\.\.\.|/\*)$", "", p) for p in out]
    return [norm(re.sub(r"/x$", "/{}", p)) for p in out]   # `/api/x`-style placeholders


routes = set()
for py in glob.glob("server/*.py"):
    for lit in re.findall(r"\"(/api/[^\"]*)\"", read(py)):
        routes.add(norm(lit))
camera_scoped = {"/api/cameras/{}" + r[len("/api"):] for r in routes}
known = routes | camera_scoped
for md in MD:
    for ep in re.findall(r"`(?:(?:GET|POST|PUT|PATCH|DELETE)\s+)?(/api/[^`\s]*)", read(md)):
        for n in variants(ep):
            if n in known or any(k.startswith(n + "/") for k in known):   # or a prefix
                continue
            if n.startswith("/api/cameras/{}/") and n.endswith("/{}"):   # /api/cameras/{id}/x
                continue
            fail("api", "%s: %s is not a registered route" % (md, ep))

# --- flags ------------------------------------------------------------------
def argparse_flags(py: str) -> set[str]:
    return set(re.findall(r"add_argument\(\s*(?:\"-\w\",\s*)?\"(--[\w-]+)\"", read(py)))


emu_flags = argparse_flags("emulator/__main__.py")
for flag in set(re.findall(r"(?<![\w-])(--[a-z][\w-]+)", read("docs/emulator.md"))):
    if flag not in emu_flags and flag not in argparse_flags("server/__main__.py"):
        fail("flags", "docs/emulator.md: %s is neither an emulator nor a server flag" % flag)

srv_flags = argparse_flags("server/__main__.py")
for md in MD:
    for cmd in re.findall(r"\./run\.sh[^\n`]*(?:\\\n[^\n`]*)*", read(md)):
        for flag in re.findall(r"(?<![\w-])(--[a-z][\w-]+)", cmd):
            if flag not in srv_flags and flag != "--help":
                fail("flags", "%s: ./run.sh %s is not a server flag" % (md, flag))

# --- protocol constants -------------------------------------------------------
from lumix import ble, liveview  # noqa: E402  (stdlib-only modules)
from lumix import models  # noqa: E402
from lumix.models import base  # noqa: E402

bp = read("docs/ble-power-protocol.md")

# Advertised state byte enum (section 2 table) == lumix.ble.ADV_STATES
sec2 = bp.split("## 2.", 1)[1].split("\n## ", 1)[0]
doc_states = {int(n): name for n, name in re.findall(r"^\| (\d+) \| `(\w+)` \|", sec2, flags=re.M)}
if doc_states != dict(ble.ADV_STATES):
    fail("constants", "ble-power-protocol.md section 2 enum %r != lumix.ble.ADV_STATES %r"
         % (doc_states, dict(ble.ADV_STATES)))
fast_doc = {int(n) for n in re.search(r"`_fast` sleep states \(([\d/]+)\)", bp).group(1).split("/")}
if fast_doc != set(ble.FAST_STATES):
    fail("constants", "doc _fast states %s != lumix.ble.FAST_STATES %s" % (fast_doc, set(ble.FAST_STATES)))
sleep_doc = {n for n, name in doc_states.items() if name.startswith("sleep")}
if sleep_doc != set(ble.SLEEP_STATES):
    fail("constants", "doc sleep_* states %s != lumix.ble.SLEEP_STATES %s" % (sleep_doc, set(ble.SLEEP_STATES)))

# Connect types: `01` SoftAP, `02` STA, `03` "SSID written"
m = re.search(r"WIFI_CONNECT_TYPE: `0(\d)` SoftAP, `0(\d)` STA, `0(\d)`", bp)
if not m or tuple(int(x) for x in m.groups()) != (ble.WIFI_SOFTAP, ble.WIFI_STA, ble.WIFI_STA_SSID_SET):
    fail("constants", "connect types in ble-power-protocol.md section 1 != lumix.ble WIFI_*")
# Purposes 03 (remote) / 05 (SoftAP)
if not re.search(r"purpose `0%d`" % ble.PURPOSE_SOFTAP, bp) or not re.search(r"purpose `0%d`" % ble.PURPOSE_REMOTE, bp):
    fail("constants", "purposes 03/05 in ble-power-protocol.md != lumix.ble.PURPOSE_*")
# Every characteristic the code talks to is in the doc's GATT map (or explained there)
for name in dir(ble):
    v = getattr(ble, name)
    if name.startswith("CH_") and isinstance(v, str) and re.match(r"[0-9a-f]{8}-", v):
        if v[:8] not in bp and v[:8] not in read("docs/bluetooth-research.md"):
            fail("constants", "lumix.ble.%s (%s) is not documented in the BLE docs" % (name, v[:8]))

# Live view: JPEG at be16(data[30:32]) + 32 (liveview.md datagram table)
lv = read("docs/liveview.md")
m = re.search(r"\| (\d+)-(\d+) \| BE16 `0x([0-9a-f]+)`: the JPEG starts at value \+ (\d+) = (\d+)", lv)
if not m:
    fail("constants", "docs/liveview.md: JPEG offset row not found")
else:
    off, _, val, add, start = int(m.group(1)), m.group(2), int(m.group(3), 16), int(m.group(4)), int(m.group(5))
    rules = base.LiveViewRules()
    if (rules.header_len_offset, rules.header_len_add) != (off, add) or val + add != start:
        fail("constants", "liveview.md offset %d/+%d != LiveViewRules %d/+%d"
             % (off, add, rules.header_len_offset, rules.header_len_add))
    jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 16 + b"\xff\xd9"
    dgram = bytearray(start) + jpeg
    dgram[off:off + 2] = struct.pack(">H", val)
    dgram[start - 2:start] = b"\xff\xd8"      # a decoy SOI in the header must not win
    if liveview.extract_jpeg(bytes(dgram)) != jpeg:
        fail("constants", "lumix.liveview.extract_jpeg does not find the JPEG at the documented offset")

# camera-models.md: every field it documents exists on the profile dataclasses
cm = read("docs/camera-models.md")
fields = {f.name for f in dataclasses.fields(base.ModelProfile)}
connect_fields = {f.name for f in dataclasses.fields(base.ConnectQuirks)}
for row in re.findall(r"^\| (`.*?) \|", cm, flags=re.M):
    if row.startswith("`capabilities"):   # capability dict keys, not dataclass fields
        continue
    for ident in re.findall(r"`([\w.]+)`", row):
        if ident.startswith("connect."):
            if ident.split(".", 1)[1] not in connect_fields:
                fail("constants", "camera-models.md: %s is not a ConnectQuirks field" % ident)
        elif ident.startswith("capabilities."):
            continue
        elif "." not in ident and ident not in fields | connect_fields:
            # bare names after a connect.x in the same cell are ConnectQuirks fields
            fail("constants", "camera-models.md: `%s` is not a ModelProfile/ConnectQuirks field" % ident)
for fn in ("for_ddd", "resolve", "get", "catalog", "register", "PROFILES"):
    if fn not in cm or not hasattr(models, fn):
        fail("constants", "camera-models.md / lumix.models disagree on %s" % fn)

# Default server port
port = re.search(r"add_argument\(\"--port\", type=int, default=(\d+)\)", read("server/__main__.py"))
if not port or "127.0.0.1:%s" % port.group(1) not in lv:
    fail("constants", "docs/liveview.md default server address != server/__main__.py --port default")

# --- report -------------------------------------------------------------------
if failures:
    print("check-docs: %d problem(s)" % len(failures))
    for f in failures:
        print("  " + f)
    sys.exit(1)
print("check-docs: ok (%d markdown files, %d code files)" % (len(MD), len(CODE)))
