# Set up an Expo app once

Goal: one entry in `~/.config/ota/projects.json`. Find the facts yourself. Ask only about real choices.

## 1. Find out

| Field | Where |
| --- | --- |
| key | `git remote get-url origin` as `github.com/org/repo`, lowercase, without `.git` |
| `app_dir` | the folder whose `package.json` depends on `expo` |
| `bundle`, icon, scheme | `npx expo config --json` in that folder, with the variant's environment |
| `env` | variant switches in `app.config.*` and `eas.json`, such as `APP_VARIANT` |
| `build`, `product` | an existing script that makes a signed device build, and where it leaves the `.app` |
| `native_extra` | folders with native code outside `ios/`: `targets`, `modules`, `plugins`, patches |

`expo-dev-client` must be a dependency, or the Expo button cannot work. Adding it changes the project, so ask first.

## 2. Ask, if there is a choice

Use your question tool (`AskUserQuestion` in Claude Code, or the equivalent) with the options you found. Put the recommended one first. If there is no such tool, ask in one short message. Typical choices:

- Several Expo apps in the repository: which one?
- Several variants: which one? Recommend the development variant with its own bundle ID, so it does not replace the store app.
- No build script: may you create one outside the repository?

Do not ask for anything you can read from the project.

## 3. Build script, when the project has none

Save it as `~/.config/ota/<slug>-build.sh`, make it executable and use its absolute path in `build`. It runs from the repository root. This is a starting point, adapt it to the project:

```bash
#!/bin/bash
set -euo pipefail
cd apps/mobile
npx expo prebuild -p ios --clean
workspace=$(ls -d ios/*.xcworkspace)
scheme=$(basename "$workspace" .xcworkspace)
xcodebuild -workspace "$workspace" -scheme "$scheme" -configuration Debug \
  -destination "generic/platform=iOS" -derivedDataPath ios/build \
  -allowProvisioningUpdates CODE_SIGN_STYLE=Automatic DEVELOPMENT_TEAM=YOURTEAMID build
```

`prebuild --clean` deletes and regenerates `ios/`. If `ios/` is tracked by Git, the project keeps manual native changes there: leave out the prebuild line.

## 4. Write the entry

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

- `build` is relative to the repository root, or absolute. It must leave one signed development `.app` at `product`, relative to `app_dir`.
- `{app}` and `{work}` in `env` become the app folder and a scratch folder.
- `scheme` is optional. The Expo button uses the `exp+<bundle>` scheme by default. If the project has only `exp+<slug>`, variants share it and the wrong app can open. Either add `exp+<bundle>` to `scheme` in the app config, with the user's OK, or set `scheme` here to one that only this variant has.
- `mark_stale` is optional: generated files under `app_dir` to mark as old before building, for scripts that regenerate `ios/` only when it looks outdated.
- `background` is optional: a photo in `~/.config/ota/site/`.

Keep the other entries in the file. Then run the OTA and tell the user what you set up.
