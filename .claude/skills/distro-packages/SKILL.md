---
# SPDX-FileCopyrightText: Florian Wilhelm
# SPDX-License-Identifier: MIT
name: distro-packages
description: Look up package names and versions in the Debian, Ubuntu, Fedora, AlmaLinux, EPEL, openSUSE and Arch repositories, for amd64 and arm64. Use before adding a package to a role, or when asked whether or under which name a distribution carries something.
---

Needs only python3 and network access, no containers. From the repository root:

```bash
python3 .claude/skills/distro-packages/packages.py shellcheck fd fd-find
```

Names are matched exactly, ignoring case, so pass every plausible spelling at once. The
output has the spelling each distribution uses, which is what belongs in the package list.

- `not found` means that name is not there, the package may have another one.
  `https://repology.org/project/<upstream-name>/versions` lists the names per distribution.
- Virtual names are not resolved: openSUSE's `python3-lxml` installs fine but is reported
  as not found, because the package behind it is called `python313-lxml` or similar.
- `LOOKUP FAILED` says nothing about the package. Retry it, do not report it as missing.
- Arch is x86_64 only; Arch Linux ARM is not queried.
- The binary can be named differently from the package (Debian's `fd-find` has `fdfind`).
