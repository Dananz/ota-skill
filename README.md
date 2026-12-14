# ota

An agent skill that puts your iPhone app on your own phone, over the air. Say "OTA" and get back one private link. Open it in Safari, tap **Install on iPhone**, done. No cable, no TestFlight, no upload to anyone's server.

| English | Hebrew |
| --- | --- |
| ![The install page in English](assets/page.png) | ![The install page in Hebrew](assets/page-he.png) |

*Demo app.*

## What it does

- Finds the app in the checkout and makes a Release build signed with your development team.
- Checks the signed package before it is published: signature, bundle ID, profile expiry and devices.
- Publishes one page per app over [Tailscale](https://tailscale.com). Nothing is public, but anyone your tailnet's access rules allow to reach the Mac can open the page. On a shared tailnet, limit the port to your own devices.
- Adds an "OTA" ribbon to the icon of native Xcode builds, so you can tell it from the store version. Your project files are not changed for it.
- Keeps the previous page when a build or a check fails.
- Shows the page in English or Hebrew, matching the language you speak with your agent.
- For Expo, installs the dev client your project builds and adds a button that opens the app on the Metro server of the same checkout.
- Can build on another Mac over SSH, including the signing step that normally fails there.

## Requirements

- A Mac with Xcode, signed in to a paid Apple Developer account. The iPhone must have been connected to it once.
- Python 3.11 or later as `python3`.
- Tailscale on the Mac and the iPhone, with HTTPS certificates enabled for the tailnet and the `tailscale` command on the Mac's `PATH`.

SwiftUI and other native Xcode projects need no setup. For an Expo app, your agent sets the project up once. It finds the details itself and asks only when there is a real choice, see [the setup guide](skills/ota/references/expo-setup.md). Capacitor is not supported yet.

## Install

```bash
npx skills add Dananz/ota-skill -g
```

Or copy `skills/ota` into the folder your agent scans for skills, such as `~/.claude/skills`.

Then ask your agent for an OTA from inside the app's project. Optional settings, your own notes, fonts and backgrounds go in `~/.config/ota`, where updates do not touch them. See [SKILL.md](skills/ota/SKILL.md#personal-settings).

## What it changes on your Mac

- `~/.ota` holds builds, pages and logs. `~/.config/ota` holds your settings, if you add any.
- A small web server starts at login (`~/Library/LaunchAgents/ota-skill.server.19800.plist`). It listens only on the Mac itself.
- `tailscale serve` publishes it on port 9800 of your tailnet. It never uses Funnel, so nothing is public.
- Xcode runs with `-allowProvisioningUpdates`, so it can create development certificates and profiles in your Apple account, as it does when you press Run.
- If a folder has an XcodeGen `project.yml` and no Xcode project, it runs `xcodegen generate` there.

- For Expo, it also publishes your Metro port the same way.

To remove it, run this from the skill's folder. It closes only the Tailscale ports the skill opened and removes the web server. Then delete `~/.ota`, `~/.config/ota` and the skill itself.

```bash
python3 ota.py uninstall
```

## License

MIT. Icons on the install page are from [Phosphor](https://phosphoricons.com), see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
