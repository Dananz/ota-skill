"""Run: python3 -m unittest test_ota   (from this folder)"""
import json
import plistlib
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from argparse import Namespace
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import ota
import server


def app(container):
    return [{"kind": "xcode", "slug": container.stem.lower(), "scheme": container.stem, "bundle": f"x.{container.stem}", "container": container}]


class Folder(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve() / "my project"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", self.root], check=True)

    def write(self, name, text=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path


class Detection(Folder):
    def test_finds_the_one_app_in_a_path_with_spaces(self):
        self.write("ios/Demo.xcodeproj/project.pbxproj")
        self.assertEqual(ota.pick_app(self.root, probe=app)["slug"], "demo")

    def test_ignores_worktrees_and_dependencies(self):
        self.write("ios/Demo.xcodeproj/project.pbxproj")
        self.write(".worktrees/a/ios/Old.xcodeproj/project.pbxproj")
        self.write("node_modules/b/Lib.xcodeproj/project.pbxproj")
        self.assertEqual(ota.pick_app(self.root, probe=app)["slug"], "demo")

    def test_several_apps_need_a_choice(self):
        self.write("a/One.xcodeproj/project.pbxproj")
        self.write("b/Two.xcodeproj/project.pbxproj")
        with self.assertRaisesRegex(ota.Stop, "(?s)several.*one.*two"):
            ota.pick_app(self.root, probe=app)
        self.assertEqual(ota.pick_app(self.root, "two", probe=app)["slug"], "two")

    def test_mac_only_project_is_refused(self):
        self.write("Mac.xcodeproj/project.pbxproj")
        with self.assertRaisesRegex(ota.Stop, "no iPhone app"):
            ota.pick_app(self.root, probe=lambda _: [])

    def test_unknown_expo_and_capacitor_are_refused(self):
        self.write("m/package.json", json.dumps({"dependencies": {"expo": "57"}}))
        self.write("m/app.json", "{}")
        self.write("m/ios/M.xcodeproj/project.pbxproj")
        self.write("c/capacitor.config.ts")
        self.write("c/ios/App/App.xcodeproj/project.pbxproj")
        with self.assertRaisesRegex(ota.Stop, "(?s)Capacitor.*Expo app without"):
            ota.pick_app(self.root, probe=app)

    def test_a_listed_project_is_found_by_either_remote_form(self):
        for url in ("git@github.com:Acme/Shop.git", "https://github.com/Acme/Shop"):
            self.assertEqual(ota.remote_key(url), "github.com/acme/shop")
        subprocess.run(["git", "-C", self.root, "remote", "add", "origin", "https://github.com/Acme/Shop.git"], check=True)
        self.write("state/projects.json", json.dumps({"github.com/acme/shop": {"slug": "shop", "kind": "expo"}}))
        with mock.patch.object(ota, "SETTINGS", self.root / "state"):
            self.assertEqual(ota.pick_app(self.root)["kind"], "expo")


class Profile(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(ota, "DEVICES", ["phone"])
        patch.start()
        self.addCleanup(patch.stop)

    def profile(self, **change):
        return {"Entitlements": {"application-identifier": "TEAM123456.com.x"}, "ProvisionedDevices": ["phone"], "TeamIdentifier": ["TEAM123456"],
                "ExpirationDate": datetime.now() + timedelta(days=30), **change}

    def test_accepts_exact_and_wildcard(self):
        self.assertEqual(ota.profile_problems(self.profile(), "com.x", "TEAM123456"), [])
        for pattern in ("*", "com.*"):
            wild = self.profile(Entitlements={"application-identifier": f"TEAM123456.{pattern}"})
            self.assertEqual(ota.profile_problems(wild, "com.x"), [])

    def test_rejects_wrong_team_expired_and_missing_phone(self):
        bad = self.profile(Entitlements={"application-identifier": "OLDPREFIX1.com.x"}, TeamIdentifier=["OTHERTEAM1"],
                           ExpirationDate=datetime(2020, 1, 1), ProvisionedDevices=["other"])
        self.assertEqual(len(ota.profile_problems(bad, "com.x", "TEAM123456")), 3)

    def test_works_without_any_configuration(self):
        with mock.patch.object(ota, "TEAM", None), mock.patch.object(ota, "DEVICES", []):
            self.assertEqual(ota.profile_problems(self.profile(), "com.x"), [])
            self.assertEqual(len(ota.profile_problems(self.profile(), "com.other")), 1)
            self.assertEqual(len(ota.profile_problems(self.profile(ProvisionedDevices=[]), "com.x")), 1)
            with self.assertRaisesRegex(ota.Stop, "no signing team"):
                ota.build_xcode({"slug": "x"}, None)


class Ribbon(Folder):
    def bundle(self, **info):
        folder = self.root / "X.app"
        folder.mkdir()
        (folder / "Info.plist").write_bytes(ota.plistlib.dumps({"CFBundleIdentifier": "a.x", "CFBundleIcons": {
            "CFBundlePrimaryIcon": {"CFBundleIconName": "X", "CFBundleIconFiles": ["X60x60"]}}, **info}))
        return folder

    def test_stamps_the_built_app_and_leaves_the_catalog_behind(self):
        folder = self.bundle(CFBundleIconName="X", **{"CFBundleIcons~ipad": {"CFBundleAlternateIcons": {"Dark": {}}}})
        ota.shutil.copy(ota.SKILL / "fixtures/icon.png", folder / "X60x60@2x.png")
        app = {"root": self.root}
        ota.stamp_app(app, folder, self.root)
        info = ota.plistlib.loads((folder / "Info.plist").read_bytes())
        self.assertNotIn("IconName", str(info))
        self.assertIn("CFBundleAlternateIcons", info["CFBundleIcons~ipad"])
        for name in info["CFBundleIcons"]["CFBundlePrimaryIcon"]["CFBundleIconFiles"]:
            self.assertTrue((folder / f"{name}@2x.png").is_file(), name)
        size = ota.run(["sips", "-g", "pixelWidth", folder / "OTAIcon60x60@3x.png"])
        self.assertIn("pixelWidth: 180", size)
        self.assertNotEqual((folder / "OTAIcon60x60@2x.png").read_bytes(), (folder / "X60x60@2x.png").read_bytes())
        self.assertTrue(app["stamped"].is_file())

    def test_a_failed_ribbon_keeps_the_normal_icon(self):
        folder = self.bundle()
        before = (folder / "Info.plist").read_bytes()
        app = {"root": self.root}
        with mock.patch.object(ota, "say") as say:
            ota.stamp_app(app, folder, self.root)
        self.assertIn("no OTA ribbon", say.call_args[0][0])
        self.assertEqual((folder / "Info.plist").read_bytes(), before)
        self.assertNotIn("stamped", app)

    def test_trouble_halfway_leaves_the_archive_as_it_was(self):
        folder = self.bundle()
        ota.shutil.copy(ota.SKILL / "fixtures/icon.png", folder / "X60x60@2x.png")
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        real, calls = ota.shutil.copyfile, []

        def full_disk(source, target):
            calls.append(target)
            if len(calls) == 3:
                Path(target).write_bytes(b"part")
                raise OSError("disk full")
            return real(source, target)
        for trouble in (mock.patch.object(ota.shutil, "copyfile", full_disk), mock.patch.object(ota.os, "replace", side_effect=OSError("x"))):
            app = {"root": self.root, "stamped": "old"}
            with trouble, mock.patch.object(ota, "say"):
                ota.stamp_app(app, folder, self.root)
            self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, before)
            self.assertNotIn("stamped", app)

    def test_a_strange_icon_setting_never_stops_the_build(self):
        folder = self.bundle(CFBundleIcons={"CFBundlePrimaryIcon": "X"})
        with mock.patch.object(ota, "say") as say:
            ota.stamp_app({"root": self.root}, folder, self.root)
        self.assertIn("no OTA ribbon", say.call_args[0][0])

    def test_finds_ipad_only_icons_and_skips_the_dark_version(self):
        folder = self.bundle()
        (folder / "Pad76x76@2x~ipad.png").write_text("1")
        self.assertEqual(ota.loose_icon({"CFBundleIcons~ipad": {"CFBundlePrimaryIcon": {"CFBundleIconFiles": ["Pad76x76"]}}}, folder).name,
                         "Pad76x76@2x~ipad.png")
        self.write("A.appiconset/light.png", "1")
        self.write("A.appiconset/dark.png", "much larger")
        self.write("A.appiconset/Contents.json", json.dumps({"images": [
            {"filename": "dark.png", "appearances": [{"appearance": "luminosity", "value": "dark"}]}, {"filename": "light.png"}, {"size": "1x1"}]}))
        self.assertEqual(ota.catalog_icon(self.root / "A.appiconset").name, "light.png")
        self.assertIsNone(ota.catalog_icon(self.root / "Missing.appiconset"))


class Expo(Folder):
    def test_only_an_unambiguous_scheme_opens_expo(self):
        info = {"CFBundleIdentifier": "a.dev", "CFBundleURLTypes": [{"CFBundleURLSchemes": ["shop", "exp+shop", "exp+a.dev"]}]}
        self.assertEqual(ota.launch_link(info, "https://h.ts.net:1"), "exp+a.dev://expo-development-client/?url=https%3A%2F%2Fh.ts.net%3A1")
        self.assertTrue(ota.launch_link(info, "", "exp+shop").startswith("exp+shop://"))
        info["CFBundleURLTypes"][0]["CFBundleURLSchemes"].pop()
        with self.assertRaises(ota.Stop):
            ota.launch_link(info, "https://h.ts.net:1")

    def test_fingerprint_ignores_generated_ios_and_sees_extras(self):
        base = [{"type": "dir", "filePath": "modules/a", "hash": "1"}]
        generated = [*base, {"type": "dir", "filePath": "ios", "hash": "2"}]
        self.assertEqual(ota.combine_fingerprint(base, {}), ota.combine_fingerprint(generated, {}))
        self.assertNotEqual(ota.combine_fingerprint(base, {"targets": "1"}), ota.combine_fingerprint(base, {"targets": "2"}))

    def test_digest_sees_uncommitted_files_but_not_ignored_ones(self):
        self.write(".gitignore", "out/")
        self.write("targets/a.swift", "1")
        first = ota.tree_digest(self.root / "targets")
        self.write("targets/out/x", "noise")
        self.assertEqual(ota.tree_digest(self.root / "targets"), first)
        self.write("targets/a.swift", "2")
        self.assertNotEqual(ota.tree_digest(self.root / "targets"), first)


    def test_broken_javascript_gives_no_button(self):
        class Broken(server.SimpleHTTPRequestHandler):
            def do_GET(self):
                manifest = self.path == "/"
                body = {"launchAsset": {"url": f"http://127.0.0.1:{self.server.server_port}/b"}} if manifest else {"message": "Unable to resolve x"}
                self.send_response(200 if manifest else 500)
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *_):
                pass
        web = server.ThreadingHTTPServer(("127.0.0.1", 0), Broken)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        with self.assertRaisesRegex(ota.Stop, "Unable to resolve x"):
            ota.check_bundle(f"http://127.0.0.1:{web.server_port}")
        with self.assertRaisesRegex(ota.Stop, "not its address"):
            ota.check_bundle(f"http://localhost:{web.server_port}")


class Publishing(Folder):
    def test_manifest_matches_xcode_over_the_air_export(self):
        info = {"CFBundleName": "Demo", "CFBundleIdentifier": "example.demo",
                "CFBundleShortVersionString": "1.2.3", "CFBundleVersion": "45"}
        item = plistlib.loads(ota.manifest("https://example.com/demo", info, "abc"))["items"][0]
        self.assertEqual(item["metadata"], {
            "bundle-identifier": "example.demo", "bundle-version": "1.2.3",
            "kind": "software", "platform-identifier": "com.apple.platform.iphoneos", "title": "Demo"})
        self.assertEqual({a["kind"] for a in item["assets"]}, {"software-package", "display-image", "full-size-image"})

    def release(self, name, text):
        folder = self.root / ".releases" / name
        folder.mkdir(parents=True)
        (folder / "v").write_text(text)
        return folder

    def test_failed_check_restores_the_old_page(self):
        live = self.root / "demo"
        ota.swap_in(self.release("demo@1", "old"), live, lambda: None)
        with self.assertRaises(ota.Stop):
            ota.swap_in(self.release("demo@2", "new"), live, mock.Mock(side_effect=ota.Stop("no answer")))
        self.assertEqual((live / "v").read_text(), "old")

    def test_first_failed_publish_leaves_no_page(self):
        with self.assertRaises(ota.Stop):
            ota.swap_in(self.release("demo@1", "new"), self.root / "demo", mock.Mock(side_effect=ota.Stop("no")))
        self.assertFalse((self.root / "demo").exists())

    def test_keeps_only_the_live_and_previous_release_of_this_app(self):
        other = self.release("demo-two@1", "other")
        for n in "123":
            ota.swap_in(self.release(f"demo@{n}", n), self.root / "demo", lambda: None)
        self.assertEqual((self.root / "demo" / "v").read_text(), "3")
        self.assertEqual(sorted(p.name for p in other.parent.iterdir()), ["demo-two@1", "demo@2", "demo@3"])

    def test_public_or_remote_proxy_is_never_reused(self):
        def config(target, funnel=False):
            return {"TCP": {"5": {"HTTPS": True}}, "Web": {"h:5": {"Handlers": {"/": {"Proxy": target}}}}, "AllowFunnel": {"h:5": funnel}}
        self.assertEqual(ota.proxies(config("http://127.0.0.1:7")), {5: 7})
        self.assertEqual(ota.proxies(config("http://127.0.0.1:7", True)), {})
        self.assertEqual(ota.proxies(config("http://10.0.0.2:7")), {})
        self.assertEqual(ota.proxies(config("http://127.0.0.1:7/sub")), {})

    def test_refresh_keeps_the_app_and_renews_everything_else(self):
        info = {"CFBundleVersion": "4", "CFBundleShortVersionString": "1.0", "CFBundleName": "Shop", "CFBundleIdentifier": "demo.shop"}
        with mock.patch.object(ota, "SITE", self.root), mock.patch.object(ota, "SETTINGS", self.root / "mine"), \
                mock.patch.multiple(ota, inspect_ipa=mock.Mock(return_value=(info, None)), launch_link=mock.Mock(), ensure_server=mock.Mock(),
                                    expo_button=mock.Mock(return_value=None), page_url=mock.Mock(return_value="https://example.com/shop"), branch_of=mock.Mock(return_value="b")):
            old = self.release("shop@1", "old")
            for name, data in (("app.ipa", b"ipa"), ("icon.png", b"i"), ("manifest.plist", b"m"), ("index.html", b"old page")):
                (old / name).write_bytes(data)
            (old / "build.json").write_text(json.dumps({"name": "Shop", "fingerprint": "f", "sha256": ota.digest_of(old / "app.ipa")}))
            ota.point(self.root / "shop", old)
            self.write("mine/site/custom.css", "new")
            app = {"slug": "shop", "root": self.root, "language": "he"}
            with mock.patch.object(ota, "check_page", side_effect=ota.Stop("no")), self.assertRaises(ota.Stop):
                ota.reuse(app, self.root, "f")
            self.assertEqual((self.root / "shop/index.html").read_text(), "old page")
            with mock.patch.object(ota, "check_page"):
                ota.reuse(app, self.root, "f")
            self.assertIn('lang="he"', (self.root / "shop/index.html").read_text())
            self.assertEqual((self.root / "shop/custom.css").read_text(), "new")
            self.assertEqual((self.root / "shop/app.ipa").read_bytes(), b"ipa")
            build = ota.published("shop")
            self.assertEqual(build["buildNumber"], "4")
            item = plistlib.loads((self.root / "shop" / build["manifest"]).read_bytes())["items"][0]
            self.assertEqual((self.root / "shop" / item["assets"][0]["url"].split("/")[-1]).read_bytes(), b"ipa")

    def test_uninstall_closes_only_its_own_ports(self):
        self.write("serve.json", json.dumps({"8081": 8081, "9801": 5}))
        with mock.patch.object(ota, "STATE", self.root), mock.patch.object(ota, "tailscale_json"), mock.patch.object(ota, "say"), \
                mock.patch.object(ota.Path, "home", return_value=self.root), mock.patch.object(ota, "run") as run, \
                mock.patch.object(ota, "proxies", return_value={8081: 8081, 9801: 6, 443: 3000}):
            ota.command_uninstall(None)
        self.assertEqual([c.args[0] for c in run.call_args_list if c.args[0][0] == "tailscale"], [["tailscale", "serve", "--https=8081", "off"]])

    def test_expo_trouble_never_blocks_the_install(self):
        app = {"root": self.root, "app_dir": "."}
        for trouble in (ota.http.client.IncompleteRead(b""), OSError("x"), ota.Stop("x")):
            with mock.patch.object(ota, "metro_port", side_effect=trouble), mock.patch.object(ota, "say"):
                self.assertIsNone(ota.expo_button(app, {}))
        full = {"TCP": {str(p): {} for p in [8605, *range(9801, 9900)]}}
        with mock.patch.object(ota, "tailscale_json", return_value=full), self.assertRaises(ota.Stop):
            ota.publish_metro(8605)

    def test_another_app_with_the_same_name_is_refused(self):
        with mock.patch.object(ota, "published", return_value={"bundle": "a.one"}), self.assertRaisesRegex(ota.Stop, "already belongs"):
            ota.publish({"slug": "app"}, None, {"CFBundleIdentifier": "a.two"}, None)

    def test_project_variables_beat_inherited_ones(self):
        app = {"root": self.root, "slug": "x", "app_dir": "a", "env": {"APP_FOLDER": "{app}"}}
        with mock.patch.dict(ota.os.environ, {"APP_FOLDER": "/other"}):
            self.assertEqual(ota.build_env(app)["APP_FOLDER"], str(self.root / "a"))

    def test_second_build_of_the_same_app_stops(self):
        with mock.patch.object(ota, "STATE", self.root), ota.lock("demo"):
            with self.assertRaisesRegex(ota.Stop, "another OTA build"):
                with ota.lock("demo"):
                    pass

    def test_foreign_tailscale_port_is_never_taken(self):
        config = {"TCP": {"9800": {"HTTPS": True}}, "Web": {"h.ts.net:9800": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:5"}}}}}
        with mock.patch.object(ota, "tailscale_json", return_value=config), mock.patch.object(ota, "run") as run:
            with self.assertRaises(ota.Stop):
                ota.serve(9800, 19800)
            ota.serve(9800, 5)
            run.assert_not_called()


class Language(unittest.TestCase):
    def test_every_language_fills_the_whole_page(self):
        languages = json.loads((ota.SKILL / "site/strings.json").read_text())
        for code, text in languages.items():
            self.assertEqual(text.keys(), languages["en"].keys(), code)
            page = ota.install_page("A <b> {{dir}}", code)
            self.assertIn(f'<html lang="{code}" dir="{text["dir"]}">', page)
            self.assertIn("A &lt;b&gt;", page)
            self.assertNotIn("<b>", page)
            self.assertIn(text["install"], page)


class Personal(Folder):
    def test_own_styling_is_used_only_when_present(self):
        with mock.patch.object(ota, "SETTINGS", self.root):
            plain = ota.install_page("A", "en")
            self.assertNotIn("custom.css", plain)
            self.assertIn('<div class="backdrop" ', plain)
            self.write("site/custom.css")
            page = ota.install_page("A", "en", "my photo.jpg")
            self.assertIn("custom.css", page)
            self.assertIn("url(my%20photo.jpg)", page)


class Remote(unittest.TestCase):
    def test_a_path_with_spaces_works_and_forwarding_never_loops(self):
        args = Namespace(command="status", project=None, app=None, lang="en", force=False)
        with mock.patch.object(ota, "BUILD_HOST", "me@mac"), mock.patch.object(ota, "REMOTE_SCRIPT", "~/my skills/ota.py"), \
                mock.patch.object(ota.subprocess, "run") as run:
            ota.over_ssh(args)
            self.assertIn('"$HOME"/', run.call_args[0][0][-1])
            self.assertEqual(ota.shlex.split(ota.shlex.split(run.call_args[0][0][-1])[2])[3], "$HOME/my skills/ota.py")
            with mock.patch.dict(ota.os.environ, {"OTA_FORWARDED": "1"}), self.assertRaisesRegex(ota.Stop, "build_host_name"):
                ota.over_ssh(args)

    def test_one_config_serves_the_building_mac_and_the_others(self):
        with mock.patch.object(ota, "BUILD_HOST", "me@mac"), mock.patch.object(ota.sys, "platform", "darwin"), \
                mock.patch.object(ota, "BUILD_HOST_NAME", "Build-Mac"), mock.patch.object(ota, "run", return_value="build-mac\n") as name:
            self.assertTrue(ota.builds_here())
            name.return_value = "laptop\n"
            self.assertFalse(ota.builds_here())
        with mock.patch.object(ota, "BUILD_HOST", None):
            self.assertTrue(ota.builds_here())

    def test_build_needs_a_remote_folder(self):
        self.enterContext(mock.patch.object(ota, "BUILD_HOST", "me@mac"))
        with self.assertRaisesRegex(ota.Stop, "--project"):
            ota.remote_arguments(Namespace(command="run", project=None, app=None, lang="en", force=False))
        got = ota.remote_arguments(Namespace(command="run", project="a b", app="x", lang="he", force=True))
        self.assertEqual(got, ["run", "--project", "a b", "--app", "x", "--lang", "he", "--force"])


class Server(Folder):
    def get(self, path):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}") as reply:
                return reply.status, reply.read()
        except urllib.error.HTTPError as error:
            return error.code, b""

    def test_changed_package_gets_fresh_install_urls_even_with_same_version(self):
        web = server.make_server(self.root, 0)
        self.port = web.server_port
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        base = f"http://127.0.0.1:{self.port}/demo"
        app = {"slug": "demo", "root": self.root, "language": "he"}
        info = {"CFBundleName": "Demo", "CFBundleIdentifier": "example.demo",
                "CFBundleShortVersionString": "1.0.0", "CFBundleVersion": "7"}
        packages, manifests = set(), set()
        with mock.patch.object(server.Handler, "log_message"), mock.patch.object(ota, "SITE", self.root), \
                mock.patch.object(ota, "SETTINGS", self.root / "empty"), mock.patch.object(ota, "ensure_server"), \
                mock.patch.object(ota, "write_icon"), mock.patch.object(ota, "page_url", return_value=base):
            for body in ("first", "other"):
                ota.publish(app, self.write("out.ipa", body), info, None)
                build = json.loads(self.get("/demo/build.json")[1])
                path = "/demo/" + build["manifest"]
                item = plistlib.loads(self.get(path)[1])["items"][0]
                url = item["assets"][0]["url"]
                with urllib.request.urlopen(url) as response:
                    self.assertEqual(response.read(), body.encode())
                packages.add(url)
                manifests.add(path)
            self.assertEqual(len(packages), 2)
            self.assertEqual(len(manifests), 2)
            self.assertEqual(build.get("buildNumber"), "7")
            self.assertEqual(self.get("/demo/app.ipa"), (200, b"other"))

    def test_serves_pages_and_nothing_else(self):
        self.write("demo/index.html", "page")
        self.write("demo/build.json", json.dumps({"name": "Demo", "fingerprint": "f",
                                                        "expo": {"port": 1, "folder": str(self.root), "launch": "exp+a://"}}))
        self.write("bare/app.ipa", "x")
        self.write(".new-demo/index.html", "secret")
        self.write(".new-demo/build.json", "{}")
        web = server.make_server(self.root, 0)
        self.port = web.server_address[1]
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        with mock.patch.object(server.Handler, "log_message"):
            self.assertEqual(self.get("/demo/"), (200, b"page"))
            self.assertEqual(json.loads(self.get("/demo/build.json")[1]), {"name": "Demo", "expo": {"launch": "exp+a://", "live": False}})
            self.assertNotIn(b"folder", self.get("/demo/BUILD.JSON")[1])
            for path in ("/", "/bare/", "/.new-demo/index.html", "/%2enew-demo/index.html", "/../../etc/hosts", "/none/build.json", "/%252enew-demo/build.json"):
                self.assertEqual(self.get(path)[0], 404, path)


class Metro(Folder):
    def test_a_port_taken_by_another_checkout_is_not_live(self):
        class Status(server.SimpleHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"packager-status:running")

            def log_message(self, *_):
                pass
        web = server.ThreadingHTTPServer(("127.0.0.1", 0), Status)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        self.assertTrue(server.metro_is_live(web.server_address[1], Path.cwd()))
        self.assertFalse(server.metro_is_live(web.server_address[1], self.root))


if __name__ == "__main__":
    unittest.main()
