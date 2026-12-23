#!/usr/bin/env python3
"""
lint_zmk_config.py - offline static analysis for a ZMK user-config repo.

Checks performed (no west/Zephyr toolchain required):
  1. matrix-transform map <-> keymap binding count consistency
  2. every layer has exactly N bindings (N = transform map size)
  3. every behavior reference (&foo) used in the keymap exists in ZMK's
     behaviors.dtsi / dt-bindings
  4. every keycode / parameter is a symbol defined in dt-bindings/zmk/keys.h
  5. layer indices used by &mo/&lt/&to and by input-listener `layers` exist
  6. shield wiring sanity: GPIOs referenced exist on the board connector,
     no GPIO reused between kscan matrix and other peripherals (i2c, adc)
  7. keymap `#define` layer aliases are all actually used
  8. Kconfig/CMake symbol cross-check (.conf keys exist upstream)

Usage:  python3 lint_zmk_config.py <config-repo> <zmk-repo>
"""
import os
import re
import sys
from collections import defaultdict

fail = []
warn = []
ok = []


def F(msg):
    fail.append(msg)


def W(msg):
    warn.append(msg)


def OK(msg):
    ok.append(msg)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def read(p):
    with open(p, encoding="utf-8", errors="replace") as f:
        return f.read()


def strip_c_comments(text):
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"//[^\n]*", " ", text)
    return text


def find_one(root, basename):
    for dirpath, _dirs, files in os.walk(root):
        if ".git" in dirpath:
            continue
        if basename in files:
            return os.path.join(dirpath, basename)
    return None



def node_body(text, name):
    """Return the brace-balanced body of node `name { ... }` (comments stripped)."""
    m = re.search(r"\b" + re.escape(name) + r"\s*(?:@[0-9a-fA-F]+)?\s*\{", text)
    if not m:
        return None
    i = m.end() - 1
    depth = 0
    for j in range(i, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return text[i + 1:j]
    return None


# --------------------------------------------------------------------------- #
# 1. parse upstream symbol tables
# --------------------------------------------------------------------------- #
def load_defines(path):
    names = set()
    for m in re.finditer(r"^\s*#\s*define\s+([A-Za-z_][A-Za-z0-9_]*)\b(?!\()", read(path), re.M):
        names.add(m.group(1))
    return names


def load_layer_defs(text, repo=None):
    """Resolve layer-index #defines in a keymap, following quoted #includes of local
    headers (e.g. config/corne_psp_layers.h) and chained aliases
    (#define NAV CORNE_PSP_LAYER_NAV -> 3). Non-numeric defines are ignored."""
    raw = {}
    texts = []
    if repo:
        cfg = os.path.join(repo, "config")
        for inc in re.findall(r'#include\s+"([^"]+)"', text):
            cand = os.path.normpath(os.path.join(cfg, inc))
            if os.path.exists(cand):
                texts.append(read(cand))
    texts.append(text)
    for t in texts:
        for name, val in re.findall(r"#define\s+(\w+)\s+(\S+)", t):
            raw.setdefault(name, val)
    out = {}
    for name in raw:
        val, hops = raw[name], 0
        while val in raw and hops < 8:
            val, hops = raw[val], hops + 1
        if val.isdigit():
            out[name] = val
    return out


def load_behavior_names(zmk):
    """Node labels of every behavior in app/dts/behaviors*.dtsi."""
    names = set()
    files = [os.path.join(zmk, "app/dts/behaviors.dtsi")]
    bdir = os.path.join(zmk, "app/dts/behaviors")
    if os.path.isdir(bdir):
        files += [os.path.join(bdir, f) for f in os.listdir(bdir) if f.endswith(".dtsi")]
    for p in files:
        if not os.path.exists(p):
            continue
        txt = strip_c_comments(read(p))
        for m in re.finditer(r"^\s*([A-Za-z_][\w]*)\s*:\s*[\w-]+\s*\{", txt, re.M):
            names.add(m.group(1))
    return names


def load_func_macros(zmk):
    """Function-like macros (modifier wrappers: LS(), RA(), ...)."""
    names = set()
    for rel in ("app/include/dt-bindings/zmk/keys.h",
                "app/include/dt-bindings/zmk/modifiers.h"):
        p = os.path.join(zmk, rel)
        if os.path.exists(p):
            for m in re.finditer(r"^\s*#\s*define\s+([A-Za-z_]\w*)\(", read(p), re.M):
                names.add(m.group(1))
    return names


# --------------------------------------------------------------------------- #
# 2. transform + keymap
# --------------------------------------------------------------------------- #
RC_RE = re.compile(r"RC\((\d+)\s*,\s*(\d+)\)")


def parse_transform(dtsi_text):
    body = node_body(dtsi_text, "corne_psp_transform")
    if body is None:
        return None
    if "zmk,matrix-transform" not in body:
        return None
    cols = int(re.search(r"columns\s*=\s*<(\d+)>", body).group(1))
    rows = int(re.search(r"rows\s*=\s*<(\d+)>", body).group(1))
    mp = re.search(r"map\s*=\s*<(.*?)>", body, re.S)
    entries = [(int(r), int(c)) for r, c in RC_RE.findall(mp.group(1))]
    return {"columns": cols, "rows": rows, "map": entries}


def parse_layers(keymap_text):
    txt = strip_c_comments(keymap_text)
    km = node_body(txt, "keymap")
    if km is None:
        return []
    layers = []
    for m in re.finditer(r"(\w+)\s*\{", km):
        name = m.group(1)
        body = node_body(km[m.end() - 1:], name)
        # node_body expects "name {" so search again from the 'name' position
        start = km.rfind(name + " {", 0, m.end())
        if start < 0:
            start = km.rfind(name + "{", 0, m.end())
        body = node_body(km[start:], name)
        if body is None or "bindings" not in body:
            continue
        disp = re.search(r'display-name\s*=\s*"([^"]*)"', body)
        bm = re.search(r"bindings\s*=\s*<(.*?)>\s*;", body, re.S)
        if not bm:
            continue
        bindings = [b.strip() for b in bm.group(1).split("&") if b.strip()]
        layers.append({"node": name, "display_name": disp.group(1) if disp else None,
                       "raw": bindings})
    return layers


BEHAVIOR_ARITY = {
    "kp": 1,
    "mo": 1,
    "to": 1,
    "tog": 1,
    "sl": 1,
    "lt": 2,
    "mt": 2,
    "trans": 0,
    "none": 0,
    "bootloader": 0,
    "sys_reset": 0,
    "bt": 2,
    "out": 1,
    "studio_unlock": 0,
    "gresc": 0,
    "sk": 1,
    "caps_word": 0,
    "key_repeat": 0,
    "ext_power": 1,
    "rgb_ug": 1,
    "behave": 0,
}


USAGE = """usage: lint_zmk_config.py [REPO_DIR] [ZMK_DIR]

Static review of the p0vdev/zmk-config corne_psp shield.
  REPO_DIR  clone of https://github.com/p0vdev/zmk-config (default: .)
  ZMK_DIR   optional clone of https://github.com/zmkfirmware/zmk at the pinned
            revision; enables upstream symbol / board / driver cross-checks

Exit status: 0 = no FAIL findings, 1 = at least one FAIL."""


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help"):
        print(USAGE)
        return 0
    repo = sys.argv[1] if len(sys.argv) > 1 else "."
    zmk = sys.argv[2] if len(sys.argv) > 2 else None
    shield_dir = os.path.join(repo, "config", "boards", "shields", "corne_psp")
    dtsi_path = os.path.join(shield_dir, "corne_psp.dtsi")
    keymap_path = os.path.join(repo, "config", "corne_psp.keymap")
    dtsi = strip_c_comments(read(dtsi_path))
    keymap_raw = read(keymap_path)

    # ---- transform ----
    tf = parse_transform(dtsi)
    if tf is None:
        F("matrix-transform node not found")
        return report()
    n_pos = len(tf["map"])
    OK(f"transform map has {n_pos} positions, columns={tf['columns']}, rows={tf['rows']}")
    maxc = max(c for _r, c in tf["map"])
    maxr = max(rr for rr, _c in tf["map"])
    if maxc >= tf["columns"]:
        F(f"transform uses column {maxc} but columns=<{tf['columns']}>")
    if maxr >= tf["rows"]:
        F(f"transform uses row {maxr} but rows=<{tf['rows']}>")
    dup = [p for p, n in defaultdict(int, {}).items()]
    seen = defaultdict(int)
    for p in tf["map"]:
        seen[p] += 1
    for p, n in seen.items():
        if n > 1:
            F(f"transform position {p} appears {n} times")
    if len(seen) == n_pos:
        OK("transform positions are unique")

    # right-half col-offset handling
    right_ov = read(os.path.join(shield_dir, "corne_psp_right.overlay"))
    mo = re.search(r"&corne_psp_transform\s*\{([^}]*)\}", right_ov, re.S)
    col_offset = int(re.search(r"col-offset\s*=\s*<(\d+)>", mo.group(1)).group(1)) if mo else 0
    OK(f"right half col-offset = {col_offset}")

    # how many physical keys per half actually appear in the map
    left_pos = [p for p in tf["map"] if p[1] < col_offset]
    right_pos = [p for p in tf["map"] if p[1] >= col_offset]
    OK(f"map splits into {len(left_pos)} left / {len(right_pos)} right positions")

    # row3 (thumb row) wiring vs comments
    r3 = [p for p in tf["map"] if p[0] == 3]
    OK(f"row 3 (thumbs) positions: {r3}")

    # ---- layers ----
    layers = parse_layers(keymap_raw)
    OK(f"parsed {len(layers)} layers: " +
       ", ".join(f"{i}:{l['display_name'] or l['node']}" for i, l in enumerate(layers)))

    keys_names = None
    if zmk:
        kh = os.path.join(zmk, "app/include/dt-bindings/zmk/keys.h")
        keys_names = load_defines(kh)
        OK(f"loaded {len(keys_names)} keycode symbols from upstream keys.h")
        beh = load_behavior_names(zmk)
        funcs = load_func_macros(zmk)
        OK(f"loaded {len(beh)} upstream behavior node names, {len(funcs)} modifier macros")

    # layer index defs in keymap
    defs = load_layer_defs(keymap_raw, repo)
    used_defs = set()

    for idx, L in enumerate(layers):
        n = len(L["raw"])
        if n != n_pos:
            F(f"layer {idx} ({L['node']}) has {n} bindings, transform has {n_pos}")
        for b in L["raw"]:
            parts = b.split()
            if not parts:
                continue
            name = parts[0]
            args = parts[1:]
            if zmk and name not in beh and name not in ("trans", "none", "kp"):
                if name not in beh:
                    W(f"layer {idx}: behavior '&{name}' not found in upstream behaviors.dtsi")
            exp = BEHAVIOR_ARITY.get(name)
            if name == "bt":
                exp = None if len(args) in (1, 2) else exp
            if exp is not None and len(args) != exp:
                F(f"layer {idx}: '&{name}' expects {exp} arg(s), got {len(args)}: &{b}")
            if name in ("mo", "to", "tog", "sl", "lt"):
                a = args[0]
                if a in defs:
                    used_defs.add(a)
                    if int(defs[a]) >= len(layers):
                        F(f"layer {idx}: &{name} {a}={defs[a]} out of range")
                elif not a.isdigit():
                    F(f"layer {idx}: &{name} arg {a} is not a layer index/alias")
            if name == "kp" and zmk:
                for a in args:
                    base = re.sub(r"^[A-Z]+\((.*)\)$", r"\1", a)
                    mods = re.findall(r"([A-Z]+)\(", a)
                    for md in mods:
                        if md not in keys_names and md not in funcs:
                            F(f"layer {idx}: modifier macro '{md}(' unknown")
                    if base not in keys_names:
                        F(f"layer {idx}: keycode '{base}' not in keys.h")

    km_defs = set(re.findall(r"^\s*#\s*define\s+(\w+)\s+\S+", keymap_raw, re.M))
    for d, v in defs.items():
        if d in used_defs or d not in km_defs:
            continue  # used, or a shared-header constant (corne_psp_layers.h) rather than a keymap alias
        W(f"keymap #define {d}={v} is never used by a layer behavior (may be display-only)")

    # ---- input listener / scroller layers ----
    for m in re.finditer(r"layers\s*=\s*<([^>]*)>", keymap_raw):
        for tok in m.group(1).split():
            v = defs.get(tok, tok)
            if v.isdigit() and int(v) >= len(layers):
                F(f"input-listener layers=<{tok}> out of range")
            else:
                OK(f"input-listener scroller layers = {tok} -> {v} (valid)")

    # display's NAV layer cross-check (index may come from the shared header or a literal)
    disp = read(os.path.join(shield_dir, "corne_psp_display.c"))
    dnav = None
    dn = re.search(r"zmk_keymap_layer_active\(\s*(CORNE_PSP_\w*NAV\w*|NAV)\s*\)", disp)
    if dn:
        if dn.group(1) in defs:
            dnav = int(defs[dn.group(1)])
        else:
            W(f"display uses {dn.group(1)} for the NAV layer but the linter cannot resolve it "
              "to a number (is the shared header included by the keymap too?)")
    else:
        m = re.search(r"#define\s+CORNE_PSP_NAV_LAYER\s+(\d+)", disp)
        if m:
            dnav = int(m.group(1))
    if dnav is not None:
        scroller_layers = [int(defs.get(t, t)) for t in
                           re.findall(r"layers\s*=\s*<([^>]*)>", keymap_raw)[0].split()]
        if dnav in scroller_layers:
            OK(f"display NAV layer {dnav} is one of the scroller layers {scroller_layers}")
        else:
            F(f"display NAV layer {dnav} but scroller layers={scroller_layers}")
        kdefs = {v: k for k, v in defs.items() if not k.startswith("CORNE_PSP_LAYER_")}
        if kdefs.get(str(dnav)):
            OK(f"display's NAV layer {dnav} == keymap alias {kdefs[str(dnav)]}")

    # ---- gpio / pin sanity ----
    kscan = re.search(r"kscan0:\s*kscan\s*\{(.*?)\n    \};", dtsi, re.S)
    if kscan:
        body = kscan.group(1)
        rowg = re.findall(r"<&pro_micro\s+(\d+)\s+([^>]*)>", re.search(r"row-gpios\s*=(.*?);", body, re.S).group(1))
        colg = re.findall(r"<&pro_micro\s+(\d+)\s+([^>]*)>", re.search(r"col-gpios\s*=(.*?);", body, re.S).group(1))
        gpios = [int(a) for a, _ in rowg] + [int(a) for a, _ in colg]
        if len(set(gpios)) != len(gpios):
            F(f"duplicate pro_micro pins in kscan: {gpios}")
        else:
            OK(f"kscan uses {len(rowg)} rows + {len(colg)} cols, all distinct: {gpios}")
        # bus pins used elsewhere
        other = set()
        for mm in re.finditer(r"NRF_PSEL\(\w+,\s*(\d+),\s*(\d+)\)", dtsi):
            other.add(f"P{mm.group(1)}.{int(mm.group(2)):02d}")
        # adc channels -> pins (nrf52840 aQFN73 mapping)
        AIN = {0: "P0.02", 1: "P0.03", 2: "P0.04", 3: "P0.05",
               4: "P0.28", 5: "P0.29", 6: "P0.30", 7: "P0.31"}
        adc_pins = []
        for mm in re.finditer(r"io-channels\s*=\s*<&adc\s+(\d+)>", right_ov):
            adc_pins.append(AIN[int(mm.group(1))])
        board_map = {"0": "P0.08", "1": "P0.06", "2": "P0.17", "3": "P0.20", "4": "P0.22",
                     "5": "P0.24", "6": "P1.00", "7": "P0.11", "8": "P1.04", "9": "P1.06",
                     "10": "P0.09", "16": "P0.10", "19": "P0.02", "20": "P0.29", "21": "P0.31"}
        kscan_pins = {board_map[str(g)] for g in gpios}
        allpins = kscan_pins | other | set(adc_pins)
        OK(f"i2c pins: {sorted(other)}; adc pins: {adc_pins}")
        for label, s in (("i2c", other), ("adc", set(adc_pins))):
            clash = s & kscan_pins
            if clash:
                F(f"{label} pins {sorted(clash)} collide with kscan matrix pins")
        if len(set(adc_pins)) != len(adc_pins):
            F(f"both ADC channels resolved to the same pin: {adc_pins}")
        # verify right overlay comments claim matching pins
        for mm in re.finditer(r"io-channels\s*=\s*<&adc\s+(\d+)>;\s*/\*\s*(.*?)\*/", right_ov):
            ch, cmt = int(mm.group(1)), mm.group(2)
            real = AIN[ch]
            claimed = re.search(r"P[01]\.\d+", cmt)
            if claimed and claimed.group(0) != real:
                F(f"adc channel {ch} is {real} on nRF52840 but comment claims {claimed.group(0)}")
            elif claimed:
                OK(f"adc channel {ch} -> {real} matches comment")

    # ---- Kconfig symbol cross-check ----
    kconf_files = []
    if zmk:
        for dirpath, _d, files in os.walk(os.path.join(zmk, "app")):
            for fn in files:
                if fn.startswith("Kconfig"):
                    kconf_files.append(os.path.join(dirpath, fn))
    # A sparse upstream checkout that only has app/dts + app/include brings
    # app/Kconfig* along (parent files of a cone) but none of the app/src or
    # app/module files where ZMK_* is actually defined. Checking symbols
    # against that half-a-tree would warn on every line of every .conf.
    if kconf_files and not any(
            os.path.relpath(p, zmk).startswith(("app/src/", "app/module/"))
            for p in kconf_files):
        kconf_files = []
    known = set()
    deprecated = set()
    for p in kconf_files:
        txt = read(p)
        for mm in re.finditer(r"^\s*(?:menu)?config\s+(\w+)", txt, re.M):
            known.add(mm.group(1))
        # ZMK marks retired symbols by giving them a "(Deprecated) ..." prompt.
        cur = None
        for line in txt.splitlines():
            mc = re.match(r"^\s*(?:menu)?config\s+(\w+)", line)
            if mc:
                cur = mc.group(1)
                continue
            if cur and re.match(r"^\s*(?:bool|tristate)\s+\"\(Deprecated\)", line):
                deprecated.add(cur)
                cur = None
    if known:
        for conf in ("corne_psp_left.conf", "corne_psp_right.conf"):
            for line in read(os.path.join(shield_dir, conf)).splitlines():
                mm = re.match(r"(CONFIG_\w+)\s*=", line.strip())
                if not mm:
                    continue
                sym = mm.group(1)[len("CONFIG_"):]
                if sym not in known and sym.startswith("ZMK_"):
                    W(f"{conf}: CONFIG_{sym} not found in upstream ZMK Kconfig")
                elif sym not in known:
                    OK(f"{conf}: CONFIG_{sym} is external (Zephyr/module) - skipped")
                elif sym in deprecated:
                    W(f"{conf}: CONFIG_{sym} is marked '(Deprecated)' upstream - "
                      "drop it and rely on its replacement symbol")
        kc_syms = re.findall(
            r"config\s+(\w+)",
            strip_c_comments(read(os.path.join(shield_dir, "Kconfig.defconfig"))))
        for sym in kc_syms:
            if sym in deprecated:
                W("Kconfig.defconfig still sets CONFIG_%s which upstream marks "
                  "'(Deprecated)'" % sym)
        OK(f"checked .conf symbols against {len(known)} upstream Kconfig symbols "
           f"({len(deprecated)} deprecated found)")
    else:
        W("no ZMK Kconfig sources under app/src or app/module in %s - skipping the "
          ".conf symbol cross-check (a partial/sparse ZMK tree)" % (zmk or "<no zmk repo>"))

    improvement_checks(repo, zmk, shield_dir)

    return report()


# --------------------------------------------------------------------------- #
# 8. improvement / opportunity checks. These are not correctness bugs against
#    ZMK - they are smells that cost usability, battery life or rebuild time.
# --------------------------------------------------------------------------- #
def improvement_checks(repo, zmk, shield_dir):
    disp = os.path.join(shield_dir, "corne_psp_display.c")
    kconf = os.path.join(shield_dir, "Kconfig.defconfig")
    keymap = os.path.join(repo, "config", "corne_psp.keymap")
    west = os.path.join(repo, "config", "west.yml")
    leftconf = os.path.join(shield_dir, "corne_psp_left.conf")

    dcode = strip_c_comments(read(disp))
    km = read(keymap)
    kc = strip_c_comments(read(kconf))
    allconf = read(leftconf) + kc

    # ---- 8.1 LVGL fonts referenced by the display vs selected in Kconfig ----
    used = {int(m.group(1)) for m in re.finditer(r"&lv_font_montserrat_(\d+)", dcode)}
    sel = {int(m.group(1)) for m in re.finditer(r"select\s+LV_FONT_MONTSERRAT_(\d+)", kc)}
    missing = sorted(used - sel)
    if missing:
        F("display uses lv_font_montserrat_%s but Kconfig.defconfig never selects "
          "LV_FONT_MONTSERRAT_%s -> undefined symbol / link error (selected: %s)"
          % (missing, missing, sorted(sel)))
    elif used:
        OK("all %d LVGL fonts referenced by the display are select'ed in "
           "Kconfig.defconfig (%s)" % (len(used), sorted(used)))

    # ---- 8.2 mouse buttons: a pointer without a click is half a mouse -------
    has_click = re.search(r"&(mkp|mmv|msc|mwh)\b", km)
    pointing = re.search(r"ZMK_POINTING", allconf)
    if pointing and not has_click:
        W("CONFIG_ZMK_POINTING is set and the joystick drives the cursor, but the "
          "keymap binds no mouse button behaviour (&mkp/&mmv/&msc/&mwh) - the "
          "pointer can move but never click")
    elif has_click:
        OK("keymap binds at least one mouse button behaviour")

    # ---- 8.3 layer reachability from layer 0 --------------------------------
    defs = load_layer_defs(km, repo)
    layers = parse_layers(km)
    edges = {}
    for idx, L in enumerate(layers):
        for b in L["raw"]:
            parts = b.split()
            if len(parts) >= 2 and parts[0] in ("mo", "to", "tog", "lt"):
                arg = parts[2] if parts[0] == "lt" else parts[1]
                if arg.isdigit() or arg in defs:
                    edges.setdefault(idx, set()).add(int(defs.get(arg, arg)))
    seen, stack = {0}, [0]
    while stack:
        for nxt in edges.get(stack.pop(), ()):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    unreachable = [i for i in range(len(layers)) if i not in seen]
    if unreachable:
        W("layers %s are unreachable from layer 0 via &mo/&to/&tog/&lt" % unreachable)
    else:
        OK("all %d layers reachable from layer 0 (layer graph: %s)"
           % (len(layers), dict(sorted(edges.items()))))

    # ---- 8.4 emergency escape hatches ---------------------------------------
    for beh, what in (("bootloader", "re-enter the bootloader"),
                      ("sys_reset", "reset the half")):
        if re.search(r"&" + beh + r"\b", km):
            OK("keymap binds &%s (%s)" % (beh, what))
        else:
            W("keymap has no &%s binding - you cannot %s without the physical reset "
              "button" % (beh, what))

    # ---- 8.5 supply-chain pinning -------------------------------------------
    wz = read(west) if os.path.exists(west) else ""
    floats = re.findall(r"name:\s*([\w-]+)[^#]*?revision:\s*(main|master)\b", wz, re.S)
    if floats:
        W("west.yml pins floating revisions: %s - a rebuild can silently pick up new "
          "ZMK/driver code; pin commit SHAs"
          % ", ".join("%s@%s" % (n, r) for n, r in floats))
    else:
        OK("all west.yml projects are pinned to fixed revisions")
    wf = os.path.join(repo, ".github", "workflows")
    if os.path.isdir(wf):
        lint_done_in = []
        for f in sorted(os.listdir(wf)):
            txt = read(os.path.join(wf, f))
            for m in re.finditer(r"uses:\s*([\w./-]+)@(main|master)", txt):
                W("%s: reusable workflow %s@%s floats" % (f, m.group(1), m.group(2)))
            if "lint" in txt or "prospector" in txt:
                lint_done_in.append(f)
        if lint_done_in:
            OK("a workflow runs static lint checks in CI (%s)" % ", ".join(lint_done_in))
        else:
            W("no workflow runs lint/prospector - static checks only run on the developer's "
              "machine")
    if not os.path.exists(os.path.join(repo, "README.md")):
        W("config repo has no README.md - the hardware assumptions (7th column "
          "guessed onto P0.31, joystick on the right half), layer diagram and build "
          "steps are documented only in .keymap comments")

    # ---- 8.6 ZMK Studio ------------------------------------------------------
    if not re.search(r"ZMK_STUDIO|studio_unlock", allconf + km):
        W("CONFIG_ZMK_STUDIO is not enabled - every keymap tweak needs a full "
          "two-half reflash; Studio would allow live edits over USB/BLE")

    # ---- 8.7 LVGL plain lv_obj inherits the mono theme 'card' style ----------
    # theme_mono.c: lv_obj_check_type(obj, &lv_obj_class) -> styles.card = 1px
    # border + pad_all 4 + LV_PART_SCROLLBAR.  A 128x64 canvas child is bigger
    # than the 120x56 content area, so the container becomes scrollable.
    if "lv_obj_create(parent)" in dcode and not re.search(
            r"lv_obj_remove_style_all|lv_obj_set_style_pad_all\(\s*\w+\s*,\s*0", dcode):
        W("display container lv_obj keeps the theme 'card' style (1px border, "
          "pad_all=4, scrollbar part) while the 128x64 canvas child exceeds the "
          "120x56 content area - lv_obj_remove_style_all(widget->obj) drops the dead "
          "border and the scrollable")
    if "LV_OBJ_FLAG_SCROLLABLE" not in dcode:
        W("display never clears LV_OBJ_FLAG_SCROLLABLE on its canvas container")

    # ---- 8.8 dead state: fields assigned but never read -----------------------
    #  draw_main() is the only consumer of widget->state; a field that is
    #  written by a set_*() callback but never mentioned there is collected and
    #  thrown away.
    mb = re.search(r"struct corne_psp_status_state\s*\{(.*?)\n\};", dcode, re.S)
    md = re.search(r"static void draw_main\(.*?\n\}\n", dcode, re.S)
    if mb and md:
        drawbody = md.group(0)
        for fm in re.finditer(r"^\s*(?:struct\s+\w+\s+|\w+\s+)(\w+)\s*;",
                              mb.group(1), re.M):
            fld = fm.group(1)
            writes = re.findall(r"widget->state\." + fld + r"\s*=[^=]", dcode)
            read_anywhere_else = re.findall(r"(?<!->)state->" + fld + r"\b", drawbody)
            if writes and not read_anywhere_else:
                W("corne_psp_status_state.%s is stored %dx by the set_*() callbacks "
                  "but draw_main() never reads it - the display collects it and throws "
                  "it away (e.g. no charging / USB indicator)" % (fld, len(writes)))

    # ---- 8.9 duplicated layer index -------------------------------------------
    hdr = os.path.join(repo, "config", "corne_psp_layers.h")
    inc_km = re.search(r'#include\s+"corne_psp_layers\.h"', km)
    inc_disp = re.search(r'#include\s+"[^"]*corne_psp_layers\.h"', dcode)
    m = re.search(r"#define\s+CORNE_PSP_NAV_LAYER\s+(\d+)", dcode)
    if os.path.exists(hdr) and inc_km and inc_disp:
        OK("layer indices live in one place: config/corne_psp_layers.h is included by "
           "both corne_psp.keymap and corne_psp_display.c (no second literal)")
    elif m:
        n = m.group(1)
        alias = [k for k, v in defs.items() if v == n and not k.startswith("CORNE_PSP_LAYER_")]
        if alias:
            W("layer index %s is spelled twice: keymap '#define %s %s' and display "
              "'CORNE_PSP_NAV_LAYER %s' - two literals to keep in sync; derive one "
              "from the other (shared header, Kconfig int or zmk_keymap_layer_name())"
              % (n, alias[0], n, n))
    elif inc_km or inc_disp:
        W("config/corne_psp_layers.h is included by only one of the keymap and the "
          "display code - the other side still hardcodes a layer index")

    # ---- 8.10 display stack size ---------------------------------------------
    v = re.search(r"CONFIG_ZMK_DISPLAY_DEDICATED_THREAD_STACK_SIZE\s*=\s*(\d+)",
                  read(leftconf))
    if v:
        OK("display UI thread stack = %s (draws full-screen canvas + sprintf, "
           "ZMK default 3072)" % v.group(1))



    # ---- 8.11 analog ADC vs nrf-vddh battery driver (documented conflict) ----
    # Right half (peripheral) is the only ADC user. nice_nano@2.0.0 provides its
    # battery through zmk,battery-nrf-vddh, which programs SAADC oversampling=4.
    # badjeff's zmk-analog-input-driver README documents that this stalls analog
    # reads ("What if it just works 1 minute?").
    right_ov = read(os.path.join(shield_dir, "corne_psp_right.overlay"))
    has_analog = 'compatible = "zmk,analog-input"' in right_ov
    build = read(os.path.join(repo, "build.yaml"))
    if has_analog and "nice_nano@2.0.0" in build:
        uses_vddh = None
        ov = None
        if zmk:
            cand = [os.path.join(zmk, "app/boards/nicekeyboards/nice_nano",
                                 "nice_nano_nrf52840_zmk_2_0_0.overlay")]
            for c in cand:
                if os.path.exists(c):
                    ov = c
                    uses_vddh = "zmk,battery-nrf-vddh" in read(c)
        if uses_vddh or (uses_vddh is None):
            detail = ""
            if zmk:
                bw = os.path.join(zmk, "app/module/drivers/sensor/battery/battery_nrf_vddh.c")
                if os.path.exists(bw):
                    mv = re.search(r"\.oversampling\s*=\s*(\d+)", read(bw))
                    if mv:
                        detail = (" ZMK's battery_nrf_vddh.c still sets "
                                  "SAADC oversampling=%s" % mv.group(1))
            W("joystick ADC (zmk,analog-input) shares the SAADC with the nice_nano@2.0.0 "
              "battery driver (zmk,battery-nrf-vddh).%s - the analog-input-driver README "
              "documents that this oversampling setting stalls analog reads after ~1 "
              "minute; verify the joystick still moves after a minute, or ground "
              "oversampling in a ZMK fork / use the hires module" % detail)

    # ---- 8.12 joystick power budget on a battery-powered peripheral ----------
    shz = re.search(r"sampling-hz\s*=\s*<(\d+)>", right_ov)
    if shz:
        hz = int(shz.group(1))
        W("joystick polls its ADC at %d Hz continuously on the wireless peripheral and "
          "the stick potentiometers sit across 3.3V/VCC (always energised, typ. "
          "0.3-1 mA) - the driver README calls the poll-mode ADC 'not recommended for "
          "wireless builds' and points at analog-axis-hires-input-zephyr-module "
          "(polling downshift + GPIO-switched power rail); consider a switched rail and "
          "a lower sampling-hz when idle" % hz)

    # ---- 8.13 display mode label vs input scroller layer gating -------------
    if re.search(r"zmk_keymap_layer_active\(\s*CORNE_PSP_\w*NAV\w*\s*\)", dcode):
        OK("display 'SCROLL/POINTER' label uses zmk_keymap_layer_active() - same "
           "predicate the input scroller uses")
    elif re.search(r"==\s*CORNE_PSP_\w*NAV\w*", dcode):
        W("display decides SCROLL/POINTER by comparing the highest active layer "
          "index to CORNE_PSP_NAV_LAYER, but the input scroller activates on "
          "zmk_keymap_layer_active() (layer anywhere in the stack) - with NAV held "
          "under another layer the joystick scrolls while the OLED says POINTER; "
          "use zmk_keymap_layer_active(CORNE_PSP_NAV_LAYER)")


def report():
    print("\n=== PASS ===")
    for x in ok:
        print("  ok   " + x)
    print("\n=== WARN ===")
    for x in warn:
        print("  warn " + x)
    print("\n=== FAIL ===")
    for x in fail:
        print("  FAIL " + x)
    print(f"\nsummary: {len(ok)} ok, {len(warn)} warn, {len(fail)} fail")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
