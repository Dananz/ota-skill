---
name: ota
description: Install an iPhone app on the user's own phone over the air, without a cable or TestFlight. Builds and signs the app on a Mac, checks the signature and returns one private Tailscale link to an install page, with a second button for Expo dev clients. Use when the user says "OTA", "install it on my phone", "send me an install link", "תתקין לי באייפון", "תשלח לי לינק להתקנה", "תרים OTA", or runs /ota. Not for TestFlight, App Store releases, simulators, Mac apps or websites.
---

# ota

One command builds the checkout you stand in, checks the signature, publishes it and prints a link. Run it from the app's checkout, with the path of this skill's folder:

```bash
python3 <skill folder>/ota.py                        # build and publish
python3 <skill folder>/ota.py --project <folder>     # another checkout
python3 <skill folder>/ota.py --lang he              # install page in Hebrew
python3 <skill folder>/ota.py status                 # what is published
python3 <skill folder>/ota.py off --app <name>       # take one down
```

Run it yourself. A build can take several minutes, so allow at least 30 or run it in the background.

## Language

Match the language of the conversation, without asking. Pass `--lang he` when the user writes Hebrew and `--lang en` otherwise, and write your reply and the link label in the user's language. The Hebrew page is right to left. To add a language, add it to `site/strings.json`.

## Pick the right checkout

- Build the checkout that holds the change the user wants to see, often a Git worktree.
- If another agent is editing that checkout, build its latest commit from a temporary worktree instead, and say that uncommitted changes are not in the build.
- If several apps are listed, use the one the user named. Ask only if they did not name one.

## Reply

Give the `LINK:` value as a labelled Markdown link on its own line, say which branch was built, and ask the user to open it in Safari on the iPhone with Tailscale on.

- If the output says `STOPPED`, nothing new was published. Give the reason. Never send the old link as if it were new.
- If it says `ICON: no OTA ribbon`, the build is fine and keeps its normal icon. Mention it.
- A published page is not proof that the app installed. Only the user can confirm that.

## Configuration

Everything is optional and lives in `~/.ota/config.json` on the Mac, never in this skill or in a project.

| Key | Meaning |
| --- | --- |
| `team` | Apple team ID. Default: the team set in the Xcode project |
| `devices` | Device identifiers (UDIDs) every build must be signed for |
| `build_host` | SSH destination, such as `me@my-mac`, when another Mac builds |
| `remote_script` | Path of `ota.py` on that Mac. Default `~/.claude/skills/ota/ota.py` |
| `projects_root` | Where a relative `--project` is looked up. Default `~/Code` |
| `ribbon` | `false` keeps the normal app icon |
| `port`, `local_port` | Tailscale and loopback ports. Default 9800 and 19800 |

With `build_host`, `--project` is required and names a folder on that Mac. Code that exists only here must be pushed and checked out there first.

## Expo apps

An Expo app needs an entry in `~/.ota/projects.json`, keyed by its Git remote:

```json
{
  "github.com/acme/shop": {
    "slug": "shop",
    "kind": "expo",
    "bundle": "com.acme.shop.dev",
    "app_dir": "apps/mobile",
    "build": ["scripts/build-dev-client.sh"],
    "product": "ios/build/Build/Products/Debug-iphoneos/*.app",
    "env": { "APP_VARIANT": "dev" },
    "native_extra": ["targets", "modules", "plugins"],
    "icon": "assets/icon.png"
  }
}
```

- `build` is a script in the repository, relative to its root. It must leave one signed development `.app` at `product`, relative to `app_dir`. `{app}` and `{work}` in `env` become the app folder and a scratch folder.
- `native_extra` lists folders whose changes need a new native build, when Expo's fingerprint does not cover them.
- The page gets a second button that opens the app on the Metro server of the same checkout. If it prints `EXPO: no Metro runs from this checkout`, start Metro the project's way, then run it again.
- If native code did not change, the script skips the build and only refreshes that button. `--force` builds anyway.

## Rules

- Tailnet only. Never `tailscale funnel`.
- Never ask for an Apple password or app-specific password. OTA needs neither. If Xcode asks for a sign-in, stop and say so.
- Never take over a Tailscale port that belongs to something else.
- Install and Expo links work only for devices in the signing profile. A new one needs one cable connection to the Mac that builds.

## Traps

- **Signing over SSH fails** with `errSecInternalComponent`. The script moves SSH builds into the logged-in desktop session. Do not replace that with a direct `xcodebuild`.
- **iOS ignores loose icon files** while `CFBundleIconName` is in Info.plist. The ribbon depends on removing it before the export signs the app.
- **Expo's own fingerprint** includes the generated `ios/` folder. The script leaves it out.
- Logs: `~/.ota/work/<app>/build.log` and `~/.ota/server.log`.

Tests: `OTA_STATE=/nonexistent python3 -m unittest test_ota` in this folder.
