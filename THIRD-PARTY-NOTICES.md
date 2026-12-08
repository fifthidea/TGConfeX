# Third-party notices

This file records the third-party components and implementation references included in or used by this repository. Keep these notices with redistributed copies of the project.

## Pantegnos

- Project: https://github.com/FrontierTM/Pantegnos
- Purpose here: the `Pantegnos` Linux x86-64 executable is used to decode `.npvt` and `.npvs` Telegram attachments.
- License: GNU Affero General Public License v3.0 (AGPL-3.0). The upstream repository explains that releases up to and including `v9.4.3` were MIT-licensed, while later releases are AGPL-3.0.
- Binary build metadata inspected for this repository:
  - Go module version: `v0.0.11-0.20261125085209-c86a6b5a96a1+dirty`
  - VCS revision: `c86a6b5a96a127ce656d41892fb3921298438884`
  - VCS time: `2026-11-25T08:52:09Z`
  - `vcs.modified=true`; therefore the build metadata reports local source modifications in addition to the revision above.
  - Version used by this repo: `9.4.6`.

The full AGPL-3.0 license text is provided in `LICENSE`.

## Rubpy

- Project/release: https://pypi.org/project/rubpy/7.3.4/
- Used by: `send_to_rubika.py` and `rubika-login.py`.
- Version installed by the GitHub Actions workflow: `7.3.4`.
- Published license metadata for this release: GNU Lesser General Public License v3 (LGPLv3).

Rubpy remains a separate dependency and is subject to its own license and distribution terms

## Other Python dependencies

The workflow also installs third-party packages including Telethon, jdatetime, pytz, dnspython, and (for optional Rubika uploads) Rubpy. Each package remains subject to its own upstream license. Refer to the corresponding package metadata and license files for the exact terms of the versions installed in a particular run.
