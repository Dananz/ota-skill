#!/usr/bin/env python3
"""Build a signed iPhone app and publish one install page on the tailnet. See SKILL.md."""
import argparse
import contextlib
import fcntl
import glob
import hashlib
import html
import http.client
import json
import os
import plistlib
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

from server import metro_is_live

SKILL = Path(__file__).resolve().parent
STATE = Path(os.environ.get("OTA_STATE", Path.home() / ".ota"))
SITE = STATE / "site"
SETTINGS = Path(os.environ.get("OTA_CONFIG", Path.home() / ".config/ota"))  # yours, skill updates never touch it

try:
    CONFIG = json.loads((SETTINGS / "config.json").read_text())
except FileNotFoundError:
    CONFIG = {}
except ValueError as error:
    sys.exit(f"STOPPED: {SETTINGS / 'config.json'} is not valid JSON: {error}")

TEAM = CONFIG.get("team")                    # default: the team set in the Xcode project
DEVICES = CONFIG.get("devices", [])          # device identifiers every build must be signed for
BUILD_HOST = CONFIG.get("build_host")        # ssh destination of the Mac that builds, when it is not this one
BUILD_HOST_NAME = CONFIG.get("build_host_name")  # its local host name, so one config can serve every Mac
REMOTE_SCRIPT = CONFIG.get("remote_script", "~/.claude/skills/ota/ota.py")
PROJECTS_ROOT = Path(CONFIG.get("projects_root", "~/Code")).expanduser()
PUBLIC_PORT = CONFIG.get("port", 9800)
LOCAL_PORT = CONFIG.get("local_port", 19800)
SERVER_LABEL = f"ota-skill.server.{LOCAL_PORT}"
SKIP_DIRS = {"node_modules", "Pods", "build", "dist", "target", "DerivedData", "vendor"}


class Stop(Exception):
    """An expected failure with a message for the agent."""


def say(text):
    print(text, flush=True)


def run(command, cwd=None, env=None, check=True, timeout=None):
    result = subprocess.run([str(c) for c in command], cwd=cwd, env=env, text=True, timeout=timeout,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if check and result.returncode:
        raise Stop(f"{command[0]} failed: {(result.stderr or result.stdout).strip()[-1500:]}")
    return result.stdout


def run_logged(command, log, cwd=None, env=None):
    with open(log, "w") as out:
        code = subprocess.run([str(c) for c in command], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              stdout=out, stderr=subprocess.STDOUT).returncode
    if code:
        lines = Path(log).read_text(errors="replace").splitlines()
        errors = [line for line in lines if re.search(r"error:|no profiles|requires a development team", line, re.I)]
        raise Stop("build failed\n" + "\n".join((errors or lines)[-12:]) + f"\nfull log: {log}")


# ------------------------------------------------------------------ find the app

def git_root(path):
    out = run(["git", "-C", path, "rev-parse", "--show-toplevel"], check=False).strip()
    return Path(out) if out else Path(path)


def remote_key(url):
    """git@github.com:Org/Repo.git and https://github.com/Org/Repo give the same key."""
    url = re.sub(r"^\w+://", "", url.strip())
    url = re.sub(r"^[^@/]+@", "", url)
    return re.sub(r"\.git$", "", url.replace(":", "/", 1)).lower()


def project_exception(root):
    url = run(["git", "-C", root, "remote", "get-url", "origin"], check=False)
    if not url.strip():
        return None
    with contextlib.suppress(FileNotFoundError):
        return json.loads((SETTINGS / "projects.json").read_text()).get(remote_key(url))
    return None


def walk(root, depth=5):
    """Directories under root, without dependencies, build output or other worktrees."""
    root = Path(root)
    for folder, names, files in os.walk(root):
        here = Path(folder)
        bundles = [n for n in names if n.endswith((".xcodeproj", ".xcworkspace"))]
        yield here, bundles, files
        level = len(here.relative_to(root).parts)
        names[:] = [] if level >= depth else [
            n for n in sorted(names) if n not in SKIP_DIRS and not n.startswith(".") and n not in bundles]


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "app"


def ios_apps(container):
    """iPhone app schemes of one .xcodeproj or .xcworkspace."""
    flag = "-workspace" if container.suffix == ".xcworkspace" else "-project"
    listed = json.loads(run(["xcodebuild", "-list", "-json", flag, container], timeout=300))
    found, seen = [], set()
    for scheme in (listed.get("project") or listed.get("workspace") or {}).get("schemes", []):
        out = run(["xcodebuild", flag, container, "-scheme", scheme, "-configuration", "Release",
                   "-showBuildSettings", "-json"], check=False, timeout=300)
        start = out.find("[")
        for target in json.loads(out[start:]) if start >= 0 else []:
            s = target["buildSettings"]
            bundle = s.get("PRODUCT_BUNDLE_IDENTIFIER")
            if (s.get("PRODUCT_TYPE") == "com.apple.product-type.application"
                    and "iphoneos" in s.get("SUPPORTED_PLATFORMS", "") and bundle not in seen):
                seen.add(bundle)
                found.append({"kind": "xcode", "container": container, "flag": flag, "scheme": scheme,
                              "bundle": bundle, "slug": slugify(scheme), "team": s.get("DEVELOPMENT_TEAM"),
                              "icon_name": s.get("ASSETCATALOG_COMPILER_APPICON_NAME")})
    return found


def has_expo(folder, files):
    if "package.json" not in files or not any(f == "app.json" or f.startswith("app.config.") for f in files):
        return False
    with contextlib.suppress(ValueError):
        return "expo" in json.loads((folder / "package.json").read_text()).get("dependencies", {})
    return False


def find_apps(start, probe=ios_apps):
    """Every installable app for this checkout, and why anything else was refused."""
    root = git_root(start)
    exception = project_exception(root)
    if exception:
        return [{**exception, "root": root}], []
    apps, refused = [], []
    for base in dict.fromkeys([Path(start), root]):
        skipped = []
        for folder, bundles, files in walk(base):
            if any(folder.is_relative_to(s) for s in skipped):
                continue
            if has_expo(folder, files):
                refused.append(f"{folder}: Expo app without an entry in ~/.config/ota/projects.json")
                skipped.append(folder)
                continue
            if any(f.startswith("capacitor.config.") for f in files):
                refused.append(f"{folder}: Capacitor app, not supported yet")
                skipped.append(folder)
                continue
            if "project.yml" in files and not any(b.endswith(".xcodeproj") for b in bundles):
                run(["xcodegen", "generate"], cwd=folder)
                bundles = [p.name for p in folder.glob("*.xcodeproj")]
            workspaces = [b for b in bundles if b.endswith(".xcworkspace")]
            for name in workspaces or bundles:
                try:
                    found = probe(folder / name)
                except (Stop, ValueError, subprocess.TimeoutExpired) as error:
                    refused.append(f"{folder / name}: {str(error)[:200]}")
                    continue
                if not found:
                    refused.append(f"{folder / name}: no iPhone app")
                apps += [{**app, "root": root} for app in found]
        if apps:
            break
        if base != root:
            refused = []
    return apps, refused


def pick_app(start, wanted=None, probe=ios_apps):
    apps, refused = find_apps(start, probe)
    if wanted:
        apps = [a for a in apps if wanted.lower() in (a["slug"], a.get("scheme", "").lower(), a.get("bundle", "").lower())]
    if len(apps) == 1:
        return apps[0]
    if apps:
        raise Stop("several apps found, pass --app with one of:\n" + "\n".join(f"  {a['slug']}  ({a.get('bundle')})" for a in apps))
    trees = run(["git", "-C", start, "worktree", "list"], check=False).strip()
    raise Stop("\n".join([f"no iPhone app to install in {start}", *(f"  {r}" for r in refused),
                          *(["checkouts of this project:", trees] if trees else [])]))


# ------------------------------------------------------------------ build and verify

def build_env(app):
    """Project variables win over whatever the calling session left in the environment."""
    places = {"app": str(app["root"] / app.get("app_dir", "")), "work": str(STATE / "work" / app["slug"])}
    env = {**os.environ, **{key: value.format(**places) for key, value in app.get("env", {}).items()}}
    env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + env.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    return env


# Every size iOS asks for, as points and scale. The last two are for iPad.
ICON_SIZES = [("20x20", 2), ("20x20", 3), ("29x29", 2), ("29x29", 3), ("40x40", 2), ("40x40", 3),
              ("60x60", 2), ("60x60", 3), ("76x76", 2), ("83.5x83.5", 2)]


def loose_icon(info, bundle):
    """The largest plain icon file Xcode leaves in the app."""
    names = list(info.get("CFBundleIconFiles", []))
    for key in ("CFBundleIcons", "CFBundleIcons~ipad"):
        names += info.get(key, {}).get("CFBundlePrimaryIcon", {}).get("CFBundleIconFiles", [])
    return max((p for name in names for p in bundle.glob(f"{name}*.png")), key=lambda p: p.stat().st_size, default=None)


def catalog_icon(folder):
    """The largest normal-appearance image of an .appiconset, never its dark or tinted version."""
    with contextlib.suppress(OSError, ValueError, KeyError):
        images = json.loads((folder / "Contents.json").read_text())["images"]
        files = [folder / i["filename"] for i in images if i.get("filename") and not i.get("appearances")]
        return max((f for f in files if f.is_file()), key=lambda f: f.stat().st_size, default=None)
    return None


def use_plain_icons(info, names):
    """Point Info.plist at loose files. iOS prefers the asset catalog while CFBundleIconName is there."""
    info.pop("CFBundleIconName", None)
    for key in ("CFBundleIcons", "CFBundleIcons~ipad"):
        if key in info or key == "CFBundleIcons":
            icons = info.setdefault(key, {})
            primary = {k: v for k, v in icons.get("CFBundlePrimaryIcon", {}).items() if k != "CFBundleIconName"}
            icons["CFBundlePrimaryIcon"] = {**primary, "CFBundleIconFiles": names}
    return info


def stamp_app(app, bundle, work):
    """Put the OTA ribbon on the built app only, before Xcode signs the export. Never blocks the install."""
    app.pop("stamped", None)
    added = []
    try:
        for old in work.glob("icons-*"):
            shutil.rmtree(old, ignore_errors=True)
        drawn = Path(tempfile.mkdtemp(prefix="icons-", dir=work))
        info = plistlib.loads((bundle / "Info.plist").read_bytes())
        square, sharp = drawn / "square.png", drawn / "sharp.png"
        run(["sips", "-s", "format", "png", loose_icon(info, bundle) or "missing", "--out", square])
        draw_icon(app, bundle, info, sharp, 1024)
        pixels = {(points, scale): round(float(points.split("x")[0]) * scale) for points, scale in ICON_SIZES}
        run(["osascript", "-l", "JavaScript", SKILL / "stamp.js", square, sharp, drawn, 1024, *sorted(set(pixels.values()))])
        names = list(dict.fromkeys(f"OTAIcon{points}" for points, _ in ICON_SIZES))
        fresh = drawn / "Info.plist"
        fresh.write_bytes(plistlib.dumps(use_plain_icons(info, names), fmt=plistlib.FMT_BINARY))
        for (points, scale), size in pixels.items():
            added.append(bundle / f"OTAIcon{points}@{scale}x.png")
            shutil.copyfile(drawn / f"{size}.png", added[-1])
        os.replace(fresh, bundle / "Info.plist")  # last and in one step, so the app is never half changed
        app["stamped"] = drawn / "1024.png"
    except Exception as error:  # any surprise in a project's icon setup must leave a normal build
        for file in added:
            file.unlink(missing_ok=True)
        say(f"ICON: no OTA ribbon on this build. {error}")


def build_xcode(app, work):
    team = TEAM or app.get("team")
    if not team:
        raise Stop(f'no signing team. Set one in Xcode, or add {{"team": "YOURTEAMID"}} to {SETTINGS / "config.json"}')
    archive, export = work / "App.xcarchive", work / "export"
    for old in (archive, export):
        shutil.rmtree(old, ignore_errors=True)
    signing = ["CODE_SIGN_STYLE=Automatic", f"DEVELOPMENT_TEAM={team}", "-allowProvisioningUpdates"]
    run_logged(["xcodebuild", "archive", app["flag"], app["container"], "-scheme", app["scheme"],
                "-configuration", "Release", "-destination", "generic/platform=iOS",
                "-derivedDataPath", work / "derived", "-archivePath", archive, *signing],
               work / "build.log", cwd=app["root"], env=build_env(app))
    if CONFIG.get("ribbon", True):
        stamp_app(app, next((archive / "Products/Applications").glob("*.app")), work)
    options = work / "export.plist"
    options.write_bytes(plistlib.dumps({"method": "debugging", "teamID": team, "signingStyle": "automatic"}))
    run_logged(["xcodebuild", "-exportArchive", "-archivePath", archive, "-exportPath", export,
                "-exportOptionsPlist", options, "-allowProvisioningUpdates"], work / "export.log", env=build_env(app))
    ipas = list(export.glob("*.ipa"))
    if len(ipas) != 1:
        raise Stop(f"expected one ipa in {export}, found {len(ipas)}")
    return ipas[0]


def build_expo(app, work):
    root, folder = app["root"], app["root"] / app["app_dir"]
    command = [root / app["build"][0], *app["build"][1:]]
    # Some build scripts regenerate ios/ only when it looks older than the sources. Make sure it does.
    for pattern in app.get("mark_stale", []):
        for generated in folder.glob(pattern):
            os.utime(generated, (0, 0))
    run_logged(command, work / "build.log", cwd=root, env=build_env(app))
    products = glob.glob(str(folder / app["product"]))
    if len(products) != 1:
        raise Stop(f"expected one app at {app['product']}, found {len(products)}")
    stage, ipa = work / "Payload", work / "app.ipa"
    shutil.rmtree(stage, ignore_errors=True)
    ipa.unlink(missing_ok=True)
    stage.mkdir()
    run(["ditto", products[0], stage / Path(products[0]).name])
    run(["zip", "-qry", ipa, "Payload"], cwd=work)
    shutil.rmtree(stage)
    return ipa


def profile_problems(profile, bundle, team=None, now=None):
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    identifier = profile.get("Entitlements", {}).get("application-identifier", "")
    problems = []
    pattern = identifier.partition(".")[2]  # the prefix is not always the team
    if team and team not in profile.get("TeamIdentifier", []):
        problems.append(f"signed by team {', '.join(profile.get('TeamIdentifier', [])) or 'unknown'}, expected {team}")
    if not (pattern == bundle or pattern.endswith("*") and bundle.startswith(pattern[:-1])):
        problems.append(f"signed for {identifier or 'nothing'}, expected {bundle}")
    if profile.get("ExpirationDate", now) <= now:
        problems.append("the provisioning profile has expired")
    signed_for = profile.get("ProvisionedDevices", [])
    if not signed_for and not profile.get("ProvisionsAllDevices"):
        problems.append("the profile holds no devices. Connect the iPhone to this Mac by cable once")
    missing = [device for device in DEVICES if device not in signed_for]
    if missing and not profile.get("ProvisionsAllDevices"):
        problems.append(f"not signed for {', '.join(missing)}. Connect the device to this Mac by cable once")
    return problems


def inspect_ipa(ipa, work, expected_bundle=None, team=None):
    """Check the signed package itself and return its Info.plist and unpacked app."""
    unpacked = work / "check"
    shutil.rmtree(unpacked, ignore_errors=True)
    run(["ditto", "-x", "-k", ipa, unpacked])
    apps = list((unpacked / "Payload").glob("*.app"))
    if len(apps) != 1:
        raise Stop("the ipa does not hold exactly one app")
    info = plistlib.loads((apps[0] / "Info.plist").read_bytes())
    bundle = info["CFBundleIdentifier"]
    if expected_bundle and bundle != expected_bundle:
        raise Stop(f"built {bundle}, expected {expected_bundle}")
    run(["codesign", "--verify", "--deep", "--strict", apps[0]])
    raw = subprocess.run(["security", "cms", "-D", "-i", str(apps[0] / "embedded.mobileprovision")],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
    if not raw:
        raise Stop("the app has no readable provisioning profile")
    problems = profile_problems(plistlib.loads(raw), bundle, team)
    if problems:
        raise Stop("do not install this build: " + "; ".join(problems))
    return info, apps[0]


# ------------------------------------------------------------------ Expo

def tree_digest(path):
    """Hash the files Git would track under path, so build output never counts."""
    digest = hashlib.sha256()
    if not path.is_dir():
        return "absent"
    names = run(["git", "-C", path, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "."]).split("\0")
    for name in sorted(filter(None, names)):
        file = path / name
        digest.update(name.encode() + b"\0")
        digest.update(file.read_bytes() if file.is_file() else b"gone")
    return digest.hexdigest()


def combine_fingerprint(sources, extras):
    """Expo's fingerprint without the generated ios folder, plus native files it does not cover."""
    rows = sorted([s["type"], s.get("filePath") or s.get("id") or "", s.get("hash") or ""]
                  for s in sources if s.get("filePath") not in ("ios", "android"))
    return hashlib.sha256(json.dumps([rows, extras], sort_keys=True).encode()).hexdigest()


def native_fingerprint(app):
    folder = app["root"] / app["app_dir"]
    tools = sorted(glob.glob(str(app["root"] / "node_modules/.pnpm/@expo+fingerprint@*/node_modules/@expo/fingerprint/bin/cli.js"))
                   + glob.glob(str(app["root"] / "node_modules/@expo/fingerprint/bin/cli.js")))
    if not tools:
        raise Stop(f"dependencies are not installed in {app['root']}")
    out = run(["node", tools[-1], "fingerprint:generate", "--platform", "ios"], cwd=folder, env=build_env(app))
    extras = {name: tree_digest(folder / name) for name in app.get("native_extra", [])}
    if run(["git", "-C", folder, "ls-files", "ios"], check=False).strip():  # maintained by hand, not generated
        extras["ios"] = tree_digest(folder / "ios")
    extras["recipe"] = {key: str(value) for key, value in app.items() if key not in ("root", "language", "background")}
    return combine_fingerprint(json.loads(out[out.index("{"):])["sources"], extras)


def launch_link(info, metro_url, scheme=None):
    """Only a scheme this app alone has. Variants often share exp+<slug>, which can open the wrong one."""
    scheme = scheme or f"exp+{info['CFBundleIdentifier']}"
    schemes = [s for entry in info.get("CFBundleURLTypes", []) for s in entry.get("CFBundleURLSchemes", [])]
    if scheme not in schemes:
        raise Stop(f"this build has no {scheme} scheme, so it cannot open Expo from a link. See references/expo-setup.md")
    return f"{scheme}://expo-development-client/?url={quote(metro_url, safe='')}"


def metro_port(folder):
    """The Metro that runs from this exact checkout."""
    listing = run(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-a", "-c", "node", "-Fn"], check=False)
    ports = {int(line.rsplit(":", 1)[1]) for line in listing.splitlines() if line.startswith("n")}
    return next((port for port in sorted(ports) if metro_is_live(port, folder)), None)


# ------------------------------------------------------------------ Tailscale

def tailscale_json(*args):
    return json.loads(run(["tailscale", *args, "--json"]) or "{}")


def tailnet_host():
    return tailscale_json("status")["Self"]["DNSName"].rstrip(".")


def proxies(config):
    """Private HTTPS proxies of a whole loopback port, as {public port: local port}."""
    found = {}
    funnels = {name for name, on in (config.get("AllowFunnel") or {}).items() if on}
    for name, site in (config.get("Web") or {}).items():
        public = int(name.rsplit(":", 1)[1])
        handlers = site.get("Handlers") or {}
        target = urlsplit(handlers.get("/", {}).get("Proxy", ""))
        if ((config.get("TCP") or {}).get(str(public), {}).get("HTTPS") and list(handlers) == ["/"] and name not in funnels
                and target.hostname in ("127.0.0.1", "localhost") and target.path in ("", "/")):
            found[public] = target.port
    return found


def our_ports():
    """Tailscale ports this skill opened, so that uninstall closes these and nothing else."""
    with contextlib.suppress(OSError, ValueError):
        return json.loads((STATE / "serve.json").read_text())
    return {}


def serve(public, local):
    config = tailscale_json("serve", "status")
    current = proxies(config).get(public)
    if current == local:
        return
    if str(public) in (config.get("TCP") or {}):
        raise Stop(f"Tailscale port {public} belongs to something else, not touching it")
    run(["tailscale", "serve", "--bg", f"--https={public}", f"http://127.0.0.1:{local}"])
    (STATE / "serve.json").write_text(json.dumps({**our_ports(), str(public): local}))


def publish_metro(port):
    config = tailscale_json("serve", "status")
    matches = [p for p, local in proxies(config).items() if local == port]
    public = port if port in matches else next(iter(matches), None)
    if public is None:
        taken = config.get("TCP") or {}
        public = next((p for p in [port, *range(9801, 9900)] if str(p) not in taken), None)
        if public is None:
            raise Stop("no free Tailscale port for Metro")
        serve(public, port)
    url = f"https://{tailnet_host()}:{public}"
    if "packager-status" not in fetch(f"{url}/status", tries=8):
        raise Stop(f"Metro does not answer at {url}")
    return url


def fetch(url, tries=1, limit=4096):
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=10) as reply:
                return reply.read(limit).decode(errors="replace")
        except OSError as error:
            failure = error
            time.sleep(1)
    raise Stop(f"{url} does not answer: {failure}")


# ------------------------------------------------------------------ publish

def ensure_server():
    SITE.mkdir(parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    agent = Path.home() / "Library/LaunchAgents" / f"{SERVER_LABEL}.plist"
    wanted = plistlib.dumps({
        "Label": SERVER_LABEL, "RunAtLoad": True, "KeepAlive": True,
        "ProgramArguments": ["/usr/bin/python3", str(SKILL / "server.py"), str(SITE), str(LOCAL_PORT)],
        "EnvironmentVariables": {"OTA_SERVER_VERSION": hashlib.sha256((SKILL / "server.py").read_bytes()).hexdigest()},
        "StandardOutPath": str(STATE / "server.log"), "StandardErrorPath": str(STATE / "server.log")})
    loaded = subprocess.run(["launchctl", "print", f"{domain}/{SERVER_LABEL}"], capture_output=True).returncode == 0
    if not loaded or not agent.is_file() or agent.read_bytes() != wanted:
        if loaded:
            run(["launchctl", "bootout", f"{domain}/{SERVER_LABEL}"], check=False)
            time.sleep(1)
        agent.write_bytes(wanted)
        run(["launchctl", "bootstrap", domain, agent])
    for _ in range(20):
        with contextlib.suppress(OSError):
            socket.create_connection(("127.0.0.1", LOCAL_PORT), 1).close()
            break
        time.sleep(.5)
    else:
        raise Stop(f"the page server did not start, see {STATE / 'server.log'}")
    serve(PUBLIC_PORT, LOCAL_PORT)


def write_icon(app, unpacked, info, target):
    """The page shows the icon that lands on the phone, ribbon included."""
    if app.get("stamped"):
        run(["sips", "-Z", "320", app["stamped"], "--out", target])
    else:
        draw_icon(app, unpacked, info, target, 320)


def draw_icon(app, unpacked, info, target, size):
    """The sharpest icon available, as a plain PNG of this size."""
    source = app["root"] / app["app_dir"] / app["icon"] if app.get("icon") else None
    if source is None and app.get("icon_name"):
        tool = "/Applications/Xcode.app/Contents/Applications/Icon Composer.app/Contents/Executables/ictool"
        for folder, dirs, _ in os.walk(app["container"].parent):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            if f"{app['icon_name']}.icon" in dirs:
                run([tool, Path(folder) / f"{app['icon_name']}.icon", "--export-image", "--output-file", target, "--platform", "iOS",
                     "--rendition", "Default", "--width", size, "--height", size, "--scale", "1"], check=False)
                if target.is_file():
                    return
            if f"{app['icon_name']}.appiconset" in dirs:
                source = catalog_icon(Path(folder) / f"{app['icon_name']}.appiconset")
                break
    if source is None or not source.is_file():
        source = loose_icon(info, unpacked)
    if source is None:
        raise Stop("no app icon found")
    run(["sips", "-s", "format", "png", "-Z", size, source, "--out", target])


def manifest(base, info, digest):
    name = info.get("CFBundleDisplayName") or info["CFBundleName"]
    return plistlib.dumps({"items": [{
        "assets": [{"kind": "software-package", "url": f"{base}/app-{digest}.ipa"},
                   {"kind": "display-image", "url": f"{base}/icon.png"},
                   {"kind": "full-size-image", "url": f"{base}/icon.png"}],
        # Xcode exports the release version here, not the internal build number.
        "metadata": {"bundle-identifier": info["CFBundleIdentifier"], "bundle-version": info["CFBundleShortVersionString"],
                     "kind": "software", "platform-identifier": "com.apple.platform.iphoneos", "title": name}}]})


def install_files(release, base, info, digest):
    """Give iOS new URLs for new bytes. Keep the stable names for existing clients."""
    data = manifest(base, info, digest)
    name = f"manifest-{hashlib.sha256(data).hexdigest()}.plist"
    (release / "manifest.plist").write_bytes(data)
    os.link(release / "manifest.plist", release / name)
    os.link(release / "app.ipa", release / f"app-{digest}.ipa")
    return {"manifest": name, "buildNumber": info["CFBundleVersion"]}


def point(live, release):
    """Switch the live page in one step, so it never disappears."""
    link = live.with_name(f".link-{live.name}")
    link.unlink(missing_ok=True)
    link.symlink_to(Path(".releases") / release.name)
    os.replace(link, live)


def swap_in(release, live, check):
    """Make a release live, and return to the previous one if it does not answer."""
    old = live.resolve() if live.is_symlink() else None
    point(live, release)
    try:
        check()
    except BaseException:
        if old and old.is_dir():
            point(live, old)
        else:
            live.unlink()
        shutil.rmtree(release, ignore_errors=True)
        raise
    for other in release.parent.glob(f"{live.name}@*"):
        if other not in (release, old):
            shutil.rmtree(other, ignore_errors=True)


def digest_of(file):
    with open(file, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def check_page(base, folder):
    """The page, its metadata and the app must all be the ones in this folder."""
    wanted = json.loads((folder / "build.json").read_text())
    fetch(f"{base}/", tries=8)
    got = json.loads(fetch(f"{base}/build.json", limit=65536))
    if any(got.get(key) != wanted[key] for key in ("sha256", "manifest", "buildNumber")):
        raise Stop("the published page does not match this build")
    data = fetch(f"{base}/{wanted['manifest']}", limit=65536)
    if data != (folder / "manifest.plist").read_text():
        raise Stop("the published manifest does not match this build")
    url = plistlib.loads(data.encode())["items"][0]["assets"][0]["url"]
    if url != f"{base}/app-{wanted['sha256']}.ipa":
        raise Stop("the manifest points to the wrong package")
    with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=10) as reply:
        if int(reply.headers["Content-Length"]) != (folder / "app.ipa").stat().st_size:
            raise Stop("the published app has the wrong size")


def branch_of(root):
    name = run(["git", "-C", root, "branch", "--show-current"], check=False).strip()
    return name or run(["git", "-C", root, "rev-parse", "--short", "HEAD"], check=False).strip()


def page_url(slug):
    return f"https://{tailnet_host()}:{PUBLIC_PORT}/{slug}"


def install_page(name, language, background=None):
    """The page in one language. To add a language, add it to strings.json."""
    style = '<link rel="stylesheet" href="custom.css">' if (SETTINGS / "site/custom.css").is_file() else ""
    photo = f' photo" style="--photo: url({quote(background)})' if background else ""
    text = json.loads((SKILL / "site/strings.json").read_text())[language]
    words = {**{key: html.escape(value) for key, value in text.items()}, "lang": language, "name": html.escape(name), "style": style, "photo": photo,
             "title": html.escape(text["title"].format(name=name)), "strings": json.dumps(text, ensure_ascii=False).replace("<", "\\u003c")}
    return re.sub(r"{{(\w+)}}", lambda match: words[match[1]], (SKILL / "site/index.html").read_text())


def new_release(app, name):
    """A fresh folder with the page in the right language and the user's own files."""
    release = SITE / ".releases" / f"{app['slug']}@{time.time_ns()}"
    if (SETTINGS / "site").is_dir():
        shutil.copytree(SETTINGS / "site", release)
    release.mkdir(parents=True, exist_ok=True)
    (release / "index.html").write_text(install_page(name, app["language"], app.get("background")))
    return release


def publish(app, ipa, info, unpacked, fingerprint=None, expo=None):
    slug, live = app["slug"], SITE / app["slug"]
    old = published(slug)
    if old and old["bundle"] != info["CFBundleIdentifier"]:
        raise Stop(f"/{slug}/ already belongs to {old['bundle']}. Take it down with: off --app {slug}")
    ensure_server()
    base = page_url(slug)
    name = info.get("CFBundleDisplayName") or info["CFBundleName"]
    release = new_release(app, name)
    write_icon(app, unpacked, info, release / "icon.png")
    shutil.copy2(ipa, release / "app.ipa")
    digest = digest_of(release / "app.ipa")
    install = install_files(release, base, info, digest)
    (release / "build.json").write_text(json.dumps({
        "name": name, "bundle": info["CFBundleIdentifier"], "version": info["CFBundleShortVersionString"],
        "sizeBytes": ipa.stat().st_size, "sha256": digest,
        **install,
        "builtAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "branch": branch_of(app["root"]), "fingerprint": fingerprint, "expo": expo}))
    swap_in(release, live, lambda: check_page(base, release))
    return base


def published(slug):
    with contextlib.suppress(OSError, ValueError):
        return json.loads((SITE / slug / "build.json").read_text())
    return None


def check_bundle(url):
    """A running Metro can still fail to build the JavaScript. Ask for it the way the phone does."""
    try:
        ask = urllib.request.Request(f"{url}/", headers={"expo-platform": "ios", "accept": "application/expo+json,application/json"})
        with urllib.request.urlopen(ask, timeout=60) as reply:
            bundle = json.load(reply)["launchAsset"]["url"]
        if urlsplit(bundle).netloc != urlsplit(url).netloc:
            raise Stop(f"Metro sends the phone to {urlsplit(bundle).netloc}, which is not its address. Start it on a free port")
        with urllib.request.urlopen(bundle, timeout=600) as reply:
            while reply.read(1 << 20):
                pass
    except urllib.error.HTTPError as error:
        body = error.read().decode(errors="replace")
        with contextlib.suppress(ValueError, KeyError):
            body = json.loads(body)["message"]
        raise Stop(f"Metro runs but cannot build the app: {body[:400]}") from None
    except (OSError, ValueError, KeyError, http.client.HTTPException) as error:
        raise Stop(f"Metro runs but did not deliver the app: {error}") from None


def expo_button(app, info):
    """Link data for this checkout's Metro, or None with the reason printed. Never blocks the install."""
    folder = app["root"] / app["app_dir"]
    try:
        port = metro_port(folder)
        if not port:
            say("EXPO: no Metro runs from this checkout. Start it the project's way, then run this again")
            return None
        launch_link(info, "", app.get("scheme"))
        url = publish_metro(port)
        check_bundle(url)
        return {"port": port, "folder": str(folder), "launch": launch_link(info, url, app.get("scheme"))}
    except (Stop, OSError, ValueError, http.client.HTTPException) as error:
        say(f"EXPO: no button on the page. {error}")
        return None


def reuse(app, work, fingerprint):
    """Keep the published build when it is still the right, installable one. Returns its URL or None."""
    live, build = SITE / app["slug"], published(app["slug"])
    if not build or build.get("fingerprint") != fingerprint:
        return None
    try:
        if digest_of(live / "app.ipa") != build["sha256"]:
            raise Stop("the published file changed")
        info, _ = inspect_ipa(live / "app.ipa", work, app.get("bundle"), TEAM)
        launch_link(info, "")
    except (Stop, OSError, KeyError) as error:
        say(f"building again: {error}")
        return None
    ensure_server()
    build.update(expo=expo_button(app, info), branch=branch_of(app["root"]))
    release = new_release(app, build["name"])
    for name in ("app.ipa", "icon.png"):
        shutil.copy2(live / name, release / name)
    build.update(install_files(release, page_url(app["slug"]), info, build["sha256"]))
    (release / "build.json").write_text(json.dumps(build))
    swap_in(release, live, lambda: check_page(page_url(app["slug"]), release))
    return page_url(app["slug"])


@contextlib.contextmanager
def lock(slug):
    (STATE / "work" / slug).mkdir(parents=True, exist_ok=True)
    with open(STATE / "work" / slug / "lock", "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stop(f"another OTA build of {slug} is running. Wait for it, then run again") from None
        yield STATE / "work" / slug


# ------------------------------------------------------------------ commands

def command_run(args):
    app = {**pick_app(args.project, args.app), "language": args.lang}
    with lock(app["slug"]) as work:
        expo = app["kind"] == "expo"
        fingerprint = native_fingerprint(app) if expo else None
        base = reuse(app, work, fingerprint) if expo and not args.force else None
        if base:
            say("native code unchanged, the published build stays")
        else:
            dirty = run(["git", "-C", app["root"], "status", "--porcelain"], check=False).strip()
            say(f"building {app['slug']} from {app['root']} ({branch_of(app['root'])}{', with uncommitted changes' if dirty else ''})")
            old = published(app["slug"])
            try:
                ipa = build_expo(app, work) if expo else build_xcode(app, work)
                if expo and native_fingerprint(app) != fingerprint:
                    raise Stop("native files changed during the build, run again")
                info, unpacked = inspect_ipa(ipa, work, app.get("bundle"), TEAM or app.get("team"))
                base = publish(app, ipa, info, unpacked, fingerprint, expo_button(app, info) if expo else None)
            except (Stop, OSError) as error:
                kept = f"\nthe page still has the previous build from {old['builtAt']}" if old else ""
                raise Stop(f"{error}{kept}") from None
        shutil.rmtree(work / "check", ignore_errors=True)
        say(f"LINK: {base}/")


def command_status(_args):
    host = tailnet_host()
    pages = sorted(p for p in SITE.glob("[!.]*") if (p / "build.json").is_file())
    if not pages:
        say("nothing is published")
    for page in pages:
        b = published(page.name)
        say(f"{b['name']} {b['version']}  {b['branch']}  {b['builtAt']}  https://{host}:{PUBLIC_PORT}/{page.name}/")


def command_off(args):
    if not re.fullmatch(r"[a-z0-9-]+", args.app or "") or not (SITE / args.app).is_dir():
        raise Stop("pass --app with a published app, see: ota.py status")
    with lock(args.app):
        (SITE / args.app).unlink()
        for release in (SITE / ".releases").glob(f"{args.app}@*"):
            shutil.rmtree(release)
    say(f"{args.app} is no longer published")


def command_uninstall(_args):
    current = proxies(tailscale_json("serve", "status"))
    for public, local in {str(PUBLIC_PORT): LOCAL_PORT, **our_ports()}.items():
        if current.get(int(public)) == local:
            run(["tailscale", "serve", f"--https={public}", "off"])
            say(f"closed Tailscale port {public}")
    (STATE / "serve.json").unlink(missing_ok=True)
    run(["launchctl", "bootout", f"gui/{os.getuid()}/{SERVER_LABEL}"], check=False)
    (Path.home() / "Library/LaunchAgents" / f"{SERVER_LABEL}.plist").unlink(missing_ok=True)
    say(f"the page server is gone. Builds are still in {STATE}, settings in {SETTINGS}")


# ------------------------------------------------------------------ where it runs

def builds_here():
    if not BUILD_HOST:
        return True
    mine = run(["scutil", "--get", "LocalHostName"], check=False).strip() if sys.platform == "darwin" else ""
    return bool(BUILD_HOST_NAME) and mine.lower() == BUILD_HOST_NAME.lower()


def remote_arguments(args):
    if args.command == "run" and not args.project:
        raise Stop(f"builds run on {BUILD_HOST}. Pass --project with a folder there. "
                   "Local changes on this computer must be pushed and checked out there first")
    out = [args.command]
    for name in ("project", "app", "lang"):
        if getattr(args, name):
            out += [f"--{name}", getattr(args, name)]
    return out + (["--force"] if args.force else [])


def over_ssh(args):
    if os.environ.get("OTA_FORWARDED"):
        raise Stop(f"{BUILD_HOST} does not recognise itself. Set build_host_name there to: scutil --get LocalHostName")
    home, rest = ('"$HOME"/', REMOTE_SCRIPT[2:]) if REMOTE_SCRIPT.startswith("~/") else ("", REMOTE_SCRIPT)
    script = (f"OTA_FORWARDED=1 PATH=/opt/homebrew/bin:/usr/local/bin:$PATH python3 {home}{shlex.quote(rest)} "
              + shlex.join(remote_arguments(args)))
    command = f"/bin/sh -c {shlex.quote(script)}"  # the login shell there may be fish
    return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=30",
                           BUILD_HOST, command]).returncode


def in_desktop_session(args):
    """SSH cannot reach the signing keys. The logged-in desktop session can."""
    jobs = STATE / "jobs"
    jobs.mkdir(parents=True, exist_ok=True)
    name = f"ota-skill.job-{os.getpid()}-{int(time.time())}"
    log, done, job = jobs / f"{name}.log", jobs / f"{name}.exit", jobs / f"{name}.plist"
    log.touch()
    command = shlex.join([sys.executable, str(SKILL / "ota.py"), *remote_arguments(args)])
    job.write_bytes(plistlib.dumps({
        "Label": name, "RunAtLoad": True, "StandardOutPath": str(log), "StandardErrorPath": str(log),
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", "OTA_STATE": str(STATE), "OTA_CONFIG": str(SETTINGS)},
        "ProgramArguments": ["/bin/bash", "-c", f"{command}; echo $? > {shlex.quote(str(done))}"]}))
    domain = f"gui/{os.getuid()}"
    run(["launchctl", "bootstrap", domain, job])
    try:
        with open(log) as tail:
            while True:
                finished = done.is_file() and done.read_text().strip()
                sys.stdout.write(tail.read())
                sys.stdout.flush()
                if finished:
                    break
                alive = subprocess.run(["launchctl", "print", f"{domain}/{name}"], capture_output=True, text=True)
                if alive.returncode:
                    raise Stop(f"the build job disappeared, see {log}")
                time.sleep(1)
        return int(finished)
    finally:
        run(["launchctl", "bootout", f"{domain}/{name}"], check=False)
        for leftover in (job, done):
            leftover.unlink(missing_ok=True)


def resolve_project(value):
    if not value:
        return Path.cwd()
    path = Path(value).expanduser()
    for option in ([path] if path.is_absolute() else [Path.cwd() / path, PROJECTS_ROOT / path]):
        if option.is_dir():
            return option.resolve()
    raise Stop(f"no folder {value} on this Mac")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", default="run", choices=["run", "status", "off", "uninstall"])
    parser.add_argument("--project", help="checkout folder, absolute or under projects_root")
    parser.add_argument("--app", help="which app, when a project has several")
    parser.add_argument("--lang", default="en", choices=list(json.loads((SKILL / "site/strings.json").read_text())), help="language of the install page")
    parser.add_argument("--force", action="store_true", help="build even if native code is unchanged")
    args = parser.parse_args(argv)
    os.environ["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + os.environ.get("PATH", "")
    try:
        if not builds_here():
            return over_ssh(args)
        if sys.platform != "darwin":
            raise Stop(f"only a Mac can build. Set build_host in {SETTINGS / 'config.json'}")
        if args.command == "run":
            args.project = str(resolve_project(args.project))
            if os.environ.get("SSH_CONNECTION"):
                return in_desktop_session(args)
        {"run": command_run, "status": command_status, "off": command_off, "uninstall": command_uninstall}[args.command](args)
    except Stop as error:
        say(f"STOPPED: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
