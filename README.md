<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/icon-light.png">
  <img src="docs/images/icon-dark.png" alt="OTA" width="144" height="144">
</picture>

# OTA

**Say "OTA". Get a private link that installs your app on your iPhone.**

[![Agents](https://img.shields.io/badge/Claude%20Code%20%C2%B7%20Codex%20%C2%B7%20and%20more-skill-ff8a00)](#choose-your-agent)
[![License](https://img.shields.io/badge/license-MIT-ff8a00)](LICENSE)
[![Apps](https://img.shields.io/badge/SwiftUI%20%C2%B7%20UIKit%20%C2%B7%20Expo-1a1a1a)](#expo-apps)

[Claude Code](#claude-code) &middot; [Codex](#codex) &middot; [Other agents](#other-agents) &middot; [Features](#features)

</div>

Your agent builds the app on your Mac, signs it with your own Apple team, checks the result and
sends you one link. Open it in Safari, tap **Install on iPhone**, done. No cable, no TestFlight,
no upload to anyone's server.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/hero-dark.png">
  <img src="docs/images/hero-light.png" alt="Three iPhones with the install page: a native app, an Expo app with an Open with Expo button, and the page in Hebrew">
</picture>
<br><sub>A native app, an Expo app, and the same page in Hebrew. Shown with a demo app.</sub>
</p>

## Requirements

- A Mac with Xcode, signed in to a paid Apple Developer account. The iPhone must have been connected to it once.
- [Tailscale](https://tailscale.com) on the Mac and the iPhone, with HTTPS certificates enabled for the tailnet and the `tailscale` command on the Mac's `PATH`.
- Python **3.11+** as `python3`.

## Choose your agent

<a name="claude-code"></a>
<details open>
<summary><strong>Claude Code</strong></summary>

```sh
npx skills add Dananz/ota-skill -g --agent claude-code
```

Then, inside your app's project:

```text
/ota
```

</details>

<a name="codex"></a>
<details>
<summary><strong>Codex</strong></summary>

```sh
npx skills add Dananz/ota-skill -g --agent codex
```

Then, inside your app's project:

```text
$ota
```

</details>

<a name="other-agents"></a>
<details>
<summary><strong>Other agents</strong></summary>

```sh
npx skills add Dananz/ota-skill -g
```

Pick your agent from the list. You can also copy `skills/ota` into the folder your agent scans
for skills. The agent needs to run commands on your Mac.

</details>

Update with `npx skills update -g`. Your settings are kept outside the skill.

## Just ask

| You say | You get |
| --- | --- |
| "OTA" | a fresh build of this checkout and its install link |
| "OTA of the onboarding branch" | the same, from that branch |
| "תתקין לי באייפון" | the same, with the page and the reply in Hebrew |
| "what's published?" | every live page, with branch and build time |
| "take it down" | the page is gone |

## Features

- **One page per app:** the link stays the same and always has the latest build, with its version, build number, size, time and branch.
- **In-place updates:** refresh the same page in Safari to install over an existing OTA build. Each new package gets its own download URL and an Xcode-compatible manifest.
- **Checked before you tap:** signature, bundle ID, profile expiry and devices. If a build or a check fails, the previous page stays up.
- **Expo button:** a dev client gets a second button that opens it on the Metro server of the same checkout. If no native code changed, the build is skipped.
- **Your language:** English or Hebrew, right to left included. The agent follows the conversation. More languages go in one [JSON file](skills/ota/site/strings.json).
- **Build from another computer:** the work runs on your Mac over SSH, including the signing step that normally fails there.
- **Your style:** add your own fonts, styles and background photos. Updates do not touch them.
- **An icon you can tell apart:** native builds get an OTA ribbon. It is drawn on the built app only, so it cannot end up in an App Store build.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/ribbon-dark.png">
  <img src="docs/images/ribbon-light.png" alt="The same app icon twice: plain for the App Store build, with an orange ribbon for the OTA build" width="480">
</picture>
<br><sub>Both builds share one bundle ID and replace each other. The ribbon shows which one is installed.</sub>
</p>

## Expo apps

Native Xcode projects need no setup. An Expo app is set up once, by your agent: it reads the
project, asks only when there is a real choice, such as which variant, and remembers the answer.
See [the setup guide](skills/ota/references/expo-setup.md). Capacitor is not supported yet.

## Privacy

Nothing is public. The page is served through `tailscale serve`, never Funnel. Anyone your
tailnet's access rules allow to reach the Mac can open it, so on a shared tailnet limit the port
to your own devices. The skill never asks for an Apple password.

## How it works

<details>
<summary>What it changes on your Mac</summary>

- `~/.ota` holds builds, pages and logs. `~/.config/ota` holds your settings, if you add any.
- A small web server starts at login (`~/Library/LaunchAgents/ota-skill.server.19800.plist`). It listens only on the Mac itself.
- `tailscale serve` publishes it on port 9800 of your tailnet. For Expo, it also publishes your Metro port the same way.
- Xcode runs with `-allowProvisioningUpdates`, so it can create development certificates and profiles in your Apple account.
- If a folder has an XcodeGen `project.yml` and no Xcode project, it runs `xcodegen generate` there.

</details>

<details>
<summary>Settings</summary>

Everything is optional and lives in `~/.config/ota`: team, required devices, build Mac, ports,
ribbon, your own notes for the agent, and page styling. See
[Personal settings](skills/ota/SKILL.md#personal-settings).

</details>

<details>
<summary>Command line</summary>

From the skill's folder:

```sh
python3 ota.py --project ~/Code/my-app --lang en
python3 ota.py status
python3 ota.py off --app my-app
```

</details>

<details>
<summary>Uninstall</summary>

From the skill's folder:

```sh
python3 ota.py uninstall
```

It closes only the Tailscale ports the skill opened and removes the web server. Then delete
`~/.ota`, `~/.config/ota` and the skill itself.

</details>

## Contributing

`SKILL.md` is the workflow, `ota.py` builds and publishes, `server.py` serves the pages, and
`site/` is the page. Run the tests on a Mac from `skills/ota`:

```sh
OTA_CONFIG=/nonexistent python3 -m unittest test_ota
```

Issues and pull requests are welcome.

## License

[MIT](LICENSE) © Tomer Danan. Icons from [Phosphor](https://phosphoricons.com), see [third-party notices](THIRD_PARTY_NOTICES.md).
