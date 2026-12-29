---
name: ota
description: Install an iPhone app on the user's own phone over the air, without a cable or TestFlight. Builds and signs the app on a Mac, checks the signature and returns one private Tailscale link to an install page, with a second button for Expo dev clients. Use when the user says "OTA", "install it on my phone", "send me an install link", "תתקין לי באייפון", "תשלח לי לינק להתקנה", "תרים OTA", or runs /ota. Not for TestFlight, App Store releases, simulators, Mac apps or websites.
metadata:
  version: "1.0.0"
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
- For updates, ask the user to refresh the same page and check the version and build number before installing over the existing app. Deleting the app can erase local data.
- A published page is not proof that the app installed. Only the user can confirm that.

## Personal settings

Settings live in `~/.config/ota`, never in this skill or in a project, so skill updates do not touch them. All of it is optional.

- **`NOTES.md`**: the user's own rules for their Macs and projects. If it exists, read it before the first build of a session. It wins over this file.
- **`projects.json`**: Expo apps, see below.
- **`site/`**: files added to every install page, such as fonts and background photos. `site/custom.css` is linked automatically. It can set `--font`.
- **`config.json`**:

| Key | Meaning |
| --- | --- |
| `team` | Apple team ID. Default: the team set in the Xcode project |
| `devices` | Device identifiers (UDIDs) every build must be signed for |
| `build_host` | SSH destination, such as `me@my-mac`, when another Mac builds |
| `build_host_name` | That Mac's `scutil --get LocalHostName`. With it, the same file works on every Mac |
| `remote_script` | Path of `ota.py` on that Mac. Default `~/.claude/skills/ota/ota.py` |
| `projects_root` | Where a relative `--project` is looked up. Default `~/Code` |
| `ribbon` | `false` keeps the normal app icon |
| `port`, `local_port` | Tailscale and loopback ports. Default 9800 and 19800 |

When another Mac builds, `--project` is required and names a folder on that Mac. Code that exists only here must be pushed and checked out there first.

## Expo apps

- If the output says `Expo app without an entry`, set the project up yourself by following [references/expo-setup.md](references/expo-setup.md). It is needed once per project. Do not send the user to edit JSON.
- The page gets a second button that opens the app on the Metro server of the same checkout. If it prints `EXPO: no Metro runs from this checkout`, start Metro the project's way, then run it again.
- If native code did not change, the script skips the build and only refreshes that button. `--force` builds anyway.

## Rules

- Tailnet only. Never `tailscale funnel`. On a shared tailnet, others may be able to open the page, depending on its access rules.
- `ota.py uninstall` removes the web server and the skill's Tailscale ports. Run it only when the user asks to remove the skill.
- Never ask for an Apple password or app-specific password. OTA needs neither. If Xcode asks for a sign-in, stop and say so.
- Never take over a Tailscale port that belongs to something else.
- Install and Expo links work only for devices in the signing profile. A new one needs one cable connection to the Mac that builds.

## Traps

- **Signing over SSH fails** with `errSecInternalComponent`. The script moves SSH builds into the logged-in desktop session. Do not replace that with a direct `xcodebuild`.
- **iOS ignores loose icon files** while `CFBundleIconName` is in Info.plist. The ribbon depends on removing it before the export signs the app.
- **Expo's own fingerprint** includes the generated `ios/` folder. The script leaves it out, unless the project tracks `ios/` in Git.
- Logs: `~/.ota/work/<app>/build.log` and `~/.ota/server.log`.

Tests: `OTA_CONFIG=/nonexistent python3 -m unittest test_ota` in this folder.
